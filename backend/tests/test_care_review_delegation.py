"""The barn owner delegates health-records review to managers and trainers (FF-10-R007 slice 3, founder C90), behind
CARE_DOCUMENT_REVIEW_ENABLED: barn-wide, reaching a horse only under that horse's owner's grant, and ended at once."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_care_document_review import EXPIRES, ISSUED, on, run  # noqa: E402,F401
from test_care_document_review_rule import accepting, grant, person, queued  # noqa: E402
from test_horse_documents_a9 import _upload, world  # noqa: E402,F401,F811

PATH = "/api/care/review-delegates"


def delegate(db, by, who, delegated=True, version=0):
    async def steps(as_, _db):
        return await as_(by, "put", f"{PATH}/{who['id']}", json={"delegated": delegated, "version": version})
    return run(db, steps)


def seen(db, by):
    async def steps(as_, _db):
        return await as_(by, "get", PATH)
    return run(db, steps)


def setup(client, world, role="barn_manager"):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    return db, hid, doc, person(client, world, "barn_owner")[0], person(client, world, role)[0]


def test_it_needs_both_the_grant_and_the_delegation(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    assert delegate(db, lead, who).status_code == 200
    assert queued(db, who) == []                                            # no grant yet
    grant(world)
    assert queued(db, who) == [doc["id"]]
    assert accepting(db, who, hid, doc) == 200


def test_withdrawing_the_grant_stops_every_delegate_on_that_horse_at_once(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    assert queued(db, who) == [doc["id"]]
    grant(world, granted=False)
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 403


def test_ending_it_takes_effect_at_once_and_is_never_refused_as_out_of_date(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    assert delegate(db, lead, who, delegated=False, version=99).status_code == 200
    assert queued(db, who) == []
    row = db.horse_health_review_delegations.find_one({"delegate_user_id": who["id"]})
    assert [h["delegated"] for h in row["history"]] == [True, False] and row["version"] == 2


def test_giving_it_is_checked_against_the_version_read(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    delegate(db, lead, who)
    delegate(db, lead, who, delegated=False, version=1)
    assert delegate(db, lead, who, version=1).status_code == 409
    assert delegate(db, lead, who, version=2).status_code == 200


def test_admin_stands_as_the_barn_owner(client, world, on):
    db, hid, doc, _, who = setup(client, world)
    admin, _ = person(client, world, "admin")
    grant(world)
    assert delegate(db, admin, who).status_code == 200
    assert queued(db, who) == [doc["id"]]


def test_any_trainer_of_the_barn_may_be_named_and_needs_the_grant_too(client, world, on):
    db, hid, doc, lead, who = setup(client, world, role="trainer")
    delegate(db, lead, who)
    assert queued(db, who) == []
    grant(world)
    assert queued(db, who) == [doc["id"]]


def test_only_the_barn_owner_or_admin_delegates(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    other, _ = person(client, world, "barn_manager")
    assert delegate(db, other, who).status_code == 403
    assert seen(db, other).status_code == 403
    owner = {"id": world["owner_id"], "role": "horse_owner", "barn_id": world["bid"], "full_name": "O"}
    assert delegate(db, owner, who).status_code == 403


def test_only_a_manager_or_trainer_of_this_barn_can_be_named(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    groom, _ = person(client, world, "groom")
    assert delegate(db, lead, groom).status_code == 422
    assert delegate(db, lead, {"id": "nobody-here"}).status_code == 422
    assert db.horse_health_review_delegations.count_documents({}) == 0


def test_it_stops_when_the_barn_owner_who_gave_it_leaves_and_says_so(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    other, _ = person(client, world, "barn_owner")
    grant(world)
    delegate(db, lead, who)
    db.users.update_one({"id": lead["id"]}, {"$set": {"role": "horse_owner"}})
    assert queued(db, who) == []
    row = next(p for p in seen(db, other).json()["people"] if p["user_id"] == who["id"])
    assert row["delegated"] is False and row["lapsed"] == "delegator_left"


def test_it_stops_when_the_delegate_stops_being_a_manager_here(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    db.users.update_one({"id": who["id"]}, {"$set": {"role": "groom"}})
    assert accepting(db, {**who, "role": "groom"}, hid, doc) == 403


def test_a_delegate_who_owns_the_horse_never_reviews_it(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [who["id"]]}})
    assert queued(db, who) == []


def test_the_list_names_the_barns_managers_and_trainers_and_nobody_else(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    trainer, _ = person(client, world, "trainer")
    person(client, world, "groom")
    assert delegate(db, lead, who).status_code == 200
    people = {p["user_id"]: p for p in seen(db, lead).json()["people"]}
    assert {who["id"], trainer["id"]} <= set(people)
    assert {p["role"] for p in people.values()} == {"barn_manager", "trainer"}
    assert people[who["id"]]["delegated"] is True and people[trainer["id"]]["delegated"] is False


def test_it_is_audited(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    delegate(db, lead, who)
    assert db.audit_log.count_documents({"action": "care.health_review_delegation.set", "resource_id": who["id"]}) == 1
