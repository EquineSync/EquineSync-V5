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


def ended(db, person, **scope):
    from core import care_review_delegation as delegation

    async def steps(as_, _db):
        await delegation.end_for(_db, person["id"], **scope)
    run(db, steps)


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
    """Their session still says manager, so only the check on the barn's members stops them."""
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    assert delegate(db, lead, who).status_code == 200
    assert queued(db, who) == [doc["id"]]
    db.users.update_one({"id": who["id"]}, {"$set": {"role": "groom"}})
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 403


def test_a_suspension_pauses_it_and_reinstatement_brings_it_back(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    db.users.update_one({"id": lead["id"]}, {"$set": {"account_status": "suspended"}})
    assert queued(db, who) == []
    db.users.update_one({"id": lead["id"]}, {"$set": {"account_status": "active"}})
    assert queued(db, who) == [doc["id"]]


def test_closing_the_delegators_account_ends_it_for_good(client, world, on):
    from core import care_review_delegation as delegation
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    ended(db, lead)
    assert queued(db, who) == []
    assert db.horse_health_review_delegations.find_one({"delegate_user_id": who["id"]})["ended"]["reason"] == delegation.ENDED


def test_reinviting_someone_whose_staff_access_ended_does_not_bring_it_back(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    grant(world)
    delegate(db, lead, who)
    ended(db, who, barn_id=world["bid"])
    assert queued(db, who) == []                                            # they are still a member: only the row stops them
    assert delegate(db, lead, who, version=2).status_code == 200            # a fresh choice brings it back
    row = db.horse_health_review_delegations.find_one({"delegate_user_id": who["id"]})
    assert "ended" not in row
    assert queued(db, who) == [doc["id"]]


def test_the_real_account_close_ends_it(client, world, on):
    from core import account_lifecycle
    db, hid, doc, lead, who = setup(client, world)
    delegate(db, lead, who)

    async def steps(as_, _db):
        await account_lifecycle.anonymize_and_deactivate_user(_db, db.users.find_one({"id": lead["id"]}, {"_id": 0}),
                                                              performed_by={"id": "a1"}, reason="test")
    run(db, steps)
    assert db.horse_health_review_delegations.find_one({"delegate_user_id": who["id"]})["delegated"] is False


def test_the_real_end_of_staff_access_ends_it(client, world, on):
    from core import barn_staff_end
    db, hid, doc, lead, who = setup(client, world)
    delegate(db, lead, who)

    async def steps(as_, _db):
        await barn_staff_end._end_grants_here(_db, who["id"], world["bid"], lead, "2026-11-04T00:00:00+00:00")
    run(db, steps)
    assert db.horse_health_review_delegations.find_one({"delegate_user_id": who["id"]})["delegated"] is False


def test_a_failure_ending_it_is_recorded_and_stops_nothing_else(client, world, on, monkeypatch):
    from core import account_lifecycle
    from core import care_review_delegation as delegation
    db, hid, doc, lead, who = setup(client, world)

    async def fails(*_a, **_k):
        raise RuntimeError("the database went away")
    monkeypatch.setattr(delegation, "end_for", fails)

    async def steps(as_, _db):
        await account_lifecycle.anonymize_and_deactivate_user(_db, db.users.find_one({"id": lead["id"]}, {"_id": 0}),
                                                              performed_by={"id": "a1"}, reason="test")
    run(db, steps)
    assert "review_delegations" in db.users.find_one({"id": lead["id"]})["deletion_cleanup_incomplete"]


def test_a_staff_end_left_half_done_is_taken_up_again_for_a_delegation(client, world, on):
    from core import barn_staff_end
    db, hid, doc, lead, who = setup(client, world)
    person = db.users.find_one({"id": who["id"]}, {"_id": 0})

    async def unfinished(as_, _db):
        return await barn_staff_end._unfinished(_db, person, world["bid"])
    db.account_memberships.delete_many({"user_id": who["id"]})
    db.users.update_one({"id": who["id"]}, {"$set": {"barn_id": "barn_private", "role": "horse_owner"}})
    person = db.users.find_one({"id": who["id"]}, {"_id": 0})
    assert run(db, unfinished) is False
    db.horse_health_review_delegations.insert_one({"id": "x", "barn_id": world["bid"], "delegate_user_id": who["id"], "delegated": True})
    assert run(db, unfinished) is True


def test_ending_it_in_one_barn_leaves_another_barns(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    db.horse_health_review_delegations.insert_one({"id": "x", "barn_id": "elsewhere", "delegate_user_id": who["id"], "delegated": True})
    ended(db, who, barn_id=world["bid"])
    assert db.horse_health_review_delegations.find_one({"id": "x"})["delegated"] is True


def test_ending_someone_never_named_writes_nothing(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    assert delegate(db, lead, {"id": "not-a-person"}, delegated=False).status_code == 200
    assert db.horse_health_review_delegations.count_documents({}) == 0


def test_a_barn_owner_elsewhere_is_no_delegator_here(client, world, on):
    db, hid, doc, lead, who = setup(client, world)
    assert delegate(db, {**lead, "barn_id": "barn_elsewhere"}, who).status_code in (403, 404)
    assert db.horse_health_review_delegations.count_documents({}) == 0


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
