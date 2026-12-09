"""FF-36-R006 (lead, 9 Dec): a family's event spending limit, when shared, is seen only by the rider's own trainer.

One rule decides who that is, core/barn_age_corrections.rider_trainer_ids: the rider's ``trainer_id``, or a trainer
with an active trainer-client link with an account the rider names, in the rider's barn. The same rule answers a
trainer's age correction (trainer_may_correct). For the limit, training_event_costs.trainers_who_see keeps only those
still current members of the rider's barn whose role there is trainer, and both the staff estimate read
(shared_with_me) and whether a family is offered sharing (riders_with_a_trainer) ask it. Barn managers, administrators and people given
training management see no shared limit, whatever their link to the rider.

In memory (the fake store from test_community_help); the API path over MongoDB is in test_training_event_costs.
"""
from __future__ import annotations

import asyncio

import pytest

from core import barn_age_corrections as ages
from core import training_event_costs as tc
from test_community_help import _DB

BARN = "barn-1"


def run(coro):
    return asyncio.run(coro)


def _user(uid, role, **extra):
    return {"id": uid, "role": role, "barn_id": BARN, **extra}


# Everyone these tests name, as a current member of the barn with this role (core/facility_maintenance.barn_principals).
STAFF = {"t_profile": "trainer", "t_client": "trainer", "t_kid": "trainer", "t_someone": "trainer", "t_other": "trainer",
         "m1": "barn_manager", "a1": "admin", "o1": "barn_owner", "g1": "groom"}


def _db(*riders, links=(), people=None):
    db = _DB()
    db.riders.rows.extend(riders)
    db.trainer_client_links.rows.extend(links)
    db.users.rows.extend(people if people is not None else
                         [{"id": uid, "role": role, "barn_id": BARN, "full_name": uid} for uid, role in STAFF.items()])
    return db


def _link(trainer, client, **extra):
    return {"trainer_user_id": trainer, "client_user_id": client, "live": True, "state": "active", "barn_id": BARN, **extra}


ADA = {"id": "r_ada", "barn_id": BARN, "account_user_id": "ada_user"}


@pytest.mark.parametrize("rider,links,expected", [
    ({**ADA, "trainer_id": "t_profile"}, (), {"t_profile"}),
    (ADA, (_link("t_client", "ada_user"),), {"t_client"}),
    ({**ADA, "trainer_id": "t_profile"}, (_link("t_client", "ada_user"),), {"t_profile", "t_client"}),
    ({"id": "r_kid", "barn_id": BARN, "student_user_id": "kid_login"}, (_link("t_kid", "kid_login"),), {"t_kid"}),
    (ADA, (_link("t_ended", "ada_user", state="ended", live=False),), set()),
    (ADA, (_link("t_invited", "ada_user", state="invited"),), set()),
    (ADA, (_link("t_away", "ada_user", barn_id="barn-2"),), set()),
    (ADA, (_link("t_else", "someone_else"),), set()),
    ({"id": "r_none", "barn_id": BARN}, (_link("t_any", "r_none"),), set()),  # the rider's own id is not an account
])
def test_one_rule_names_the_riders_trainers(rider, links, expected):
    db = _db(rider, links=links)
    assert run(ages.rider_trainer_ids(db, rider)) == expected
    # The age correction asks the same rule about one user.
    for uid in ("t_profile", "t_client", "t_kid", "t_ended", "t_invited", "t_away", "t_else", "t_any"):
        assert run(ages.trainer_may_correct(db, {"id": uid}, rider)) is (uid in expected), uid
    assert run(ages.trainer_may_correct(db, {}, rider)) is False


def _record(**budgets):
    return {"budgets": budgets}


SHARED = {"max_cents": 61000, "share_with_trainer": True}


def test_a_shared_limit_reaches_the_riders_trainer_by_either_link():
    db = _db({**ADA, "trainer_id": "t_profile"}, links=(_link("t_client", "ada_user"),))
    record = _record(r_ada=SHARED)
    assert run(tc.shared_with_me(db, _user("t_profile", "trainer"), record)) == {"r_ada": 61000}
    assert run(tc.shared_with_me(db, _user("t_client", "trainer"), record)) == {"r_ada": 61000}


@pytest.mark.parametrize("reader", [
    _user("t_other", "trainer"),                                                # another trainer in the barn
    _user("m1", "barn_manager"),                                                # the barn manager, named as trainer below
    _user("a1", "admin"),
    _user("o1", "barn_owner"),
    _user("g1", "groom", delegated_capabilities=["training:write"]),           # training management by delegation
    _user("", "trainer"),
])
def test_no_one_else_sees_a_shared_limit(reader):
    rider = {**ADA, "trainer_id": reader["id"] if reader["role"] != "trainer" else "t_profile"}
    db = _db(rider, links=(_link(reader["id"] or "x", "ada_user"),) if reader["role"] != "trainer" else ())
    assert run(tc.shared_with_me(db, reader, _record(r_ada=SHARED))) == {}


def test_a_limit_not_shared_is_never_returned_to_the_riders_trainer():
    db = _db({**ADA, "trainer_id": "t_profile"})
    trainer = _user("t_profile", "trainer")
    assert run(tc.shared_with_me(db, trainer, _record(r_ada={"max_cents": 52000, "share_with_trainer": False}))) == {}
    assert run(tc.shared_with_me(db, trainer, _record(r_ada={"max_cents": 52000}))) == {}
    assert run(tc.shared_with_me(db, trainer, _record())) == {}
    assert run(tc.shared_with_me(db, trainer, {})) == {}


def test_each_rider_is_answered_on_their_own_and_only_in_the_readers_barn():
    other = {"id": "r_bo", "barn_id": BARN, "account_user_id": "bo_user", "trainer_id": "t_someone"}
    away = {"id": "r_away", "barn_id": "barn-2", "trainer_id": "t_profile"}
    db = _db({**ADA, "trainer_id": "t_profile"}, other, away)
    record = _record(r_ada=SHARED, r_bo={"max_cents": 7000, "share_with_trainer": True},
                     r_away={"max_cents": 9000, "share_with_trainer": True})
    assert run(tc.shared_with_me(db, _user("t_profile", "trainer"), record)) == {"r_ada": 61000}
    assert run(tc.shared_with_me(db, _user("t_someone", "trainer"), record)) == {"r_bo": 7000}


def test_the_family_is_told_which_of_its_riders_have_a_trainer():
    kid = {"id": "r_kid", "barn_id": BARN, "student_user_id": "kid_login"}
    lone = {"id": "r_lone", "barn_id": BARN, "account_user_id": "lone_user"}
    away = {"id": "r_away", "barn_id": "barn-2", "trainer_id": "t_profile"}
    db = _db({**ADA, "trainer_id": "t_profile"}, kid, lone, away, links=(_link("t_kid", "kid_login"),))
    family = _user("parent_1", "parent")
    assert run(tc.riders_with_a_trainer(db, family, ["r_lone", "r_kid", "r_ada", "r_away"])) == ["r_ada", "r_kid"]
    assert run(tc.riders_with_a_trainer(db, family, ["r_lone"])) == []
    assert run(tc.riders_with_a_trainer(db, family, [])) == []


GONE = [
    ({"id": "m1", "role": "barn_manager", "barn_id": BARN}, "a barn manager named as the rider's trainer"),
    ({"id": "t_left", "role": "trainer", "barn_id": BARN, "disabled": True}, "a trainer whose account ended"),
    ({"id": "t_left", "role": "trainer", "barn_id": BARN, "account_status": "suspended"}, "a suspended trainer"),
    ({"id": "t_left", "role": "groom", "barn_id": BARN}, "no longer a trainer here"),
    ({"id": "t_left", "role": "trainer", "barn_id": "barn-2"}, "a trainer now at another barn only"),
    (None, "no account at all"),
]


@pytest.mark.parametrize("person,why", GONE, ids=[why for _, why in GONE])
@pytest.mark.parametrize("by", ["trainer_id", "link"])
def test_a_named_trainer_who_is_not_a_current_trainer_here_sees_nothing_and_no_share_is_offered(person, why, by):
    uid = (person or {}).get("id") or "t_left"
    rider = {**ADA, "trainer_id": uid} if by == "trainer_id" else ADA
    db = _db(rider, links=(_link(uid, "ada_user"),) if by == "link" else (), people=[person] if person else [])
    assert run(ages.rider_trainer_ids(db, rider)) == {uid}    # the rule still names them; the age correction is unchanged
    assert run(tc.trainers_who_see(db, rider)) == set()
    assert run(tc.riders_with_a_trainer(db, _user("parent_1", "parent"), ["r_ada"])) == []
    # Even with a session that still says trainer, the limit is not returned.
    assert run(tc.shared_with_me(db, _user(uid, "trainer"), _record(r_ada=SHARED))) == {}


@pytest.mark.parametrize("held,sees", [("trainer", True), ("groom", False)])
def test_someone_whose_home_barn_is_elsewhere_counts_by_the_role_their_membership_here_holds(held, sees):
    # core/facility_maintenance.barn_principals: away from their home barn, a person's role is their membership's.
    rider = {**ADA, "trainer_id": "t_visit"}
    db = _db(rider, people=[{"id": "t_visit", "role": "trainer", "barn_id": "barn-2", "full_name": "Visiting"}])
    db.account_memberships.rows.append({"id": "am_visit", "user_id": "t_visit", "barn_id": BARN, "account_id": BARN,
                                        "account_type": "facility", "source": "invite", "role": held,
                                        "role_status": "active", "membership_status": "active"})
    assert run(tc.trainers_who_see(db, rider)) == ({"t_visit"} if sees else set())
    assert run(tc.riders_with_a_trainer(db, _user("parent_1", "parent"), ["r_ada"])) == (["r_ada"] if sees else [])
    assert run(tc.shared_with_me(db, _user("t_visit", "trainer"), _record(r_ada=SHARED))) == ({"r_ada": 61000} if sees else {})


def test_one_current_trainer_is_enough_and_only_they_see_it():
    rider = {**ADA, "trainer_id": "t_left"}
    people = [{"id": "t_left", "role": "trainer", "barn_id": BARN, "disabled": True},
              {"id": "t_client", "role": "trainer", "barn_id": BARN}]
    db = _db(rider, links=(_link("t_client", "ada_user"),), people=people)
    assert run(tc.trainers_who_see(db, rider)) == {"t_client"}
    assert run(tc.riders_with_a_trainer(db, _user("parent_1", "parent"), ["r_ada"])) == ["r_ada"]
    assert run(tc.shared_with_me(db, _user("t_client", "trainer"), _record(r_ada=SHARED))) == {"r_ada": 61000}
    assert run(tc.shared_with_me(db, _user("t_left", "trainer"), _record(r_ada=SHARED))) == {}
