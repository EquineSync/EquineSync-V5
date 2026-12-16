"""Whose a request to a barn was, when the person who sent it deletes their account (core/service_request_deletion.py).

Someone on the barn's staff who asks about a horse of their own asks for themselves: what they wrote goes, and a waiting
request is declined. About any other horse they ask for the barn: only the name goes, and a waiting request stays open.
Which it was is saved when the request is sent (routes/operations.create_sr). For one sent before that was saved it is
decided at the deletion, and the hourly pass must decide the same.
"""
from datetime import datetime, timedelta, timezone

import pytest

import test_account_deletion_barn_requests as barn_requests
import test_owner_arena_request_becomes_booking as booked
from core import account_lifecycle as al
from core import leasee_grants, platform_assist
from core.service_request_fence import REQUESTED_AS
from test_account_deletion_billing import _delete
from test_care_editor_recovery import run_db

REQUESTS, CALENDAR = barn_requests.REQUESTS, barn_requests.CALENDAR
NAME, WORDS, THEN, DAY = barn_requests.NAME, barn_requests.WORDS, barn_requests.THEN, barn_requests.DAY
TRAINER, HORSE = "a14_trainer", "h-tied"
SOON = (datetime.now(timezone.utc) + timedelta(days=90)).isoformat()


def _lease(uid, barn, **over):
    """As core/leasee_grants.py stores one that has started."""
    return {"id": "lease", "barn_id": barn, "horse_id": HORSE, "grant_type": "lessee", "grantee_user_id": uid,
            "granted_by_user_id": "u-barn", "status": "active", "starts_at": THEN, "activated_at": THEN,
            "ends_at": None, "revoked_at": None, "history": [], "created_at": THEN, "updated_at": THEN, **over}


def _ward(uid, barn, **link):
    """A minor owner, and this person as their verified guardian."""
    return {
        "users": [{"id": "u-ward", "email": "ward@example.test", "full_name": "Wren Ward", "role": "rider",
                   "barn_id": barn, "minor_status": "minor_13_to_17", "student_profile_id": "stu-ward",
                   "email_verified": True, "account_status": "active", "role_status": "active"}],
        "student_profiles": [{"id": "stu-ward", "barn_id": barn, "display_name": "Wren Ward",
                              "minor_status": "minor_13_to_17", "linked_user_id": "u-ward"}],
        "guardian_links": [{"id": "link", "barn_id": barn, "student_profile_id": "stu-ward", "guardian_user_id": uid,
                            "status": "active", "consent_status": "granted", "authority_scopes": ["COMMUNICATION"],
                            "created_at": THEN, **link}]}


def _record(uid, barn):
    return {"owners": [{"id": "own-rec", "barn_id": barn, "full_name": "Paper Owner", "user_id": uid}]}


# What makes a horse a person's own: what the horse itself names, and the other rows.
TIES = {
    "owner": lambda uid, barn: ({"owner_user_id": uid}, {}),
    "co-owner": lambda uid, barn: ({"secondary_owner_ids": [uid]}, {}),
    "rider": lambda uid, barn: ({"rider_user_ids": [uid]}, {}),
    "owner-record": lambda uid, barn: ({"owner_id": "own-rec"}, _record(uid, barn)),
    "lease": lambda uid, barn: ({"lessee_user_ids": [uid]}, {"horse_access_grants": [_lease(uid, barn)]}),
    "guardian": lambda uid, barn: ({"owner_id": "u-ward"}, _ward(uid, barn)),
}


def _horse(barn, **named):
    return {"id": HORSE, "barn_id": barn, "name": "Tally", "status": "active", **named}


def _join(db, uid, role, name, **over):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                         "barn_id": booked.BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", **over})
    return booked._headers(uid, role)


def _tied(db, uid, tie=None):
    """The horse, and whatever makes it this person's."""
    named, rows = TIES[tie](uid, booked.BARN) if tie else ({"owner_user_id": "a14_other"}, {})
    db.horses.insert_one(_horse(booked.BARN, **named))
    for collection, found in rows.items():
        db[collection].insert_many(found)


def _left(row):
    return row["status"], row["details"], row["requester_name"]


GONE, THE_BARNS = ("declined", None, NAME), ("pending", WORDS, NAME)


# ---- when it is sent -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tie", [None, *TIES])
def test_a_staff_members_request_is_their_own_only_when_the_horse_is_theirs_and_no_screen_is_told(
        client, isolated_app_database, tie):
    db = isolated_app_database
    booked._seed(db)
    trainer = _join(db, TRAINER, "trainer", "Tess Trainer")
    _tied(db, TRAINER, tie)
    asked = client.post("/api/service-requests", headers=trainer, json={**booked.ARENA, "horse_id": HORSE})
    assert asked.status_code == 200, asked.text
    rid = asked.json()["id"]
    assert barn_requests._row(db, rid)[REQUESTED_AS] == ("owner" if tie else "staff")
    listed = client.get("/api/service-requests", headers=barn_requests._ada()).json()
    assert [row["id"] for row in listed] == [rid]
    approved = barn_requests._approve(client, rid)
    assert approved.status_code == 200, approved.text
    for shown in (asked.json(), listed[0], approved.json()):
        assert shown["requested_by"] == TRAINER and REQUESTED_AS not in shown


def test_a_declined_request_is_answered_without_who_it_was_raised_as(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    rid = barn_requests._ask(client, barn_requests._olive())
    assert barn_requests._row(db, rid)[REQUESTED_AS] == "owner"
    declined = client.post(f"/api/service-requests/{rid}/decline", headers=barn_requests._ada(), json={})
    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "declined" and REQUESTED_AS not in declined.json()


def test_the_support_view_of_a_horse_has_the_whole_request_but_not_who_it_was_raised_as():
    async def check(db):
        await db.horses.insert_one(_horse("barn"))
        row = barn_requests._request(horse_id=HORSE)
        await db[REQUESTS].insert_one({**row, REQUESTED_AS: "staff"})
        assert (await platform_assist.horse_view(db, HORSE))["service_requests"] == [row]
    run_db(check)


def test_a_minor_on_an_owner_record_is_refused_as_before_unless_they_work_at_the_barn(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    student = _join(db, "a14_student", "working_student", "Sky Student", minor_status="minor_13_to_17")
    young = _join(db, "a14_young", "horse_owner", "Yuri Young", minor_status="minor_13_to_17")
    db.owners.insert_one({"id": "own-rec", "barn_id": booked.BARN, "full_name": "Paper Owner",
                          "user_ids": ["a14_student", "a14_young"]})
    db.horses.insert_one(_horse(booked.BARN, owner_id="own-rec"))
    body = {"horse_id": HORSE, "type": "grooming", "details": WORDS}
    assert client.post("/api/service-requests", headers=young, json=body).status_code == 403
    asked = client.post("/api/service-requests", headers=student, json=body)
    assert asked.status_code == 200, asked.text
    assert barn_requests._row(db, asked.json()["id"])[REQUESTED_AS] == "owner"


# ---- when the account is deleted -------------------------------------------------------------------------------------

@pytest.mark.parametrize("saved", [True, False], ids=["saved", "older"])
def test_a_trainers_request_goes_about_their_own_horse_and_stays_the_barns_about_a_clients(
        client, isolated_app_database, saved):
    db = isolated_app_database
    booked._seed(db)
    trainer = _join(db, TRAINER, "trainer", "Tess Trainer")
    _tied(db, TRAINER, "owner")
    own = barn_requests._ask(client, trainer, horse_id=HORSE)
    clients = barn_requests._ask(client, trainer, requested_time="13:00")
    if not saved:
        db[REQUESTS].update_many({}, {"$unset": {REQUESTED_AS: ""}})
    assert _delete(client, trainer).status_code == 200
    assert _left(barn_requests._row(db, own)) == GONE
    assert _left(barn_requests._row(db, clients)) == THE_BARNS
    assert barn_requests._left(db, "Tess Trainer") == []


def test_a_grooms_waiting_request_can_still_be_approved_and_its_booking_names_nobody(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    groom = _join(db, "a14_groom", "groom", "Gil Groom")
    rid = barn_requests._ask(client, groom)
    assert _delete(client, groom).status_code == 200
    assert _left(barn_requests._row(db, rid)) == THE_BARNS
    approved = barn_requests._approve(client, rid)
    assert approved.status_code == 200, approved.text
    data = db[CALENDAR].find_one({})["data"]
    assert (data["title"], data["owner_name"], data["notes"]) == (f"Arena rental · {NAME}", NAME, WORDS)
    assert barn_requests._left(db, "Gil Groom") == []


@pytest.mark.parametrize("saved", [True, False], ids=["saved", "older"])
def test_an_owner_whose_horse_was_sold_still_takes_their_own_words_with_them(client, isolated_app_database, saved):
    db = isolated_app_database
    booked._seed(db)
    rid = barn_requests._ask(client, barn_requests._olive())
    db.horses.update_one({"id": "horse_a14"}, {"$set": {"owner_user_id": "a14_other"}})
    if not saved:
        db[REQUESTS].update_many({}, {"$unset": {REQUESTED_AS: ""}})
    assert _delete(client, barn_requests._olive()).status_code == 200
    assert _left(barn_requests._row(db, rid)) == GONE


@pytest.mark.parametrize("saved,role,tie,left", [
    ("owner", "trainer", None, GONE),            # asked as the owner, then joined the staff and sold the horse
    ("staff", "horse_owner", "owner", THE_BARNS),   # asked as staff, then left the staff and bought the horse
], ids=["asked-as-owner", "asked-as-staff"])
def test_what_was_saved_when_it_was_sent_decides_whatever_has_changed_since(saved, role, tie, left):
    async def check(db):
        person = {**barn_requests.LEE, "role": role, "barn_id": "barn"}
        await db.users.insert_one(dict(person))
        named, _rows = TIES[tie](person["id"], "barn") if tie else ({}, {})
        await db.horses.insert_one(_horse("barn", **named))
        await db[REQUESTS].insert_one(barn_requests._request(horse_id=HORSE, **{REQUESTED_AS: saved}))
        await al.anonymize_and_deactivate_user(db, person, performed_by=person)
        assert _left(await db[REQUESTS].find_one({})) == left
    run_db(check)


# ---- one sent before that was saved ----------------------------------------------------------------------------------

def _staff(tie=None, *, named=None, rows=None, **person):
    """A person on the barn's staff, the horse, and the other rows: from one of TIES, or as given."""
    horse, found = TIES[tie]("u-1", "barn") if tie else (named or {}, rows or {})
    return {"role": "trainer", "barn_id": "barn", **person}, horse, found


def _member(role, **over):
    return {"account_memberships": [{"id": "am-1", "user_id": "u-1", "barn_id": "barn", "role": role,
                                     "account_type": "facility", "source": "invite", "membership_status": "active",
                                     "created_at": THEN, "updated_at": THEN, **over}]}


OLDER = {
    **{f"staff, {tie}": (_staff(tie), GONE) for tie in TIES},
    "staff, a minor on the owner record": (_staff("owner-record", minor_status="minor_13_to_17"), GONE),
    "staff, a client's horse": (_staff(named={"owner_user_id": "u-2"}), THE_BARNS),
    "staff, a lease that had run out": (_staff(rows={"horse_access_grants": [
        _lease("u-1", "barn", status="expired", ends_at=THEN)]}), THE_BARNS),
    "staff, a lease past its end that still says active": (_staff(rows={"horse_access_grants": [
        _lease("u-1", "barn", ends_at=THEN)]}), THE_BARNS),
    "staff, a lease that ended earlier": (_staff(rows={"horse_access_grants": [
        _lease("u-1", "barn", status="revoked", revoked_at=THEN, ends_at=SOON)]}), THE_BARNS),
    "staff, a lease that never started": (_staff(rows={"horse_access_grants": [
        _lease("u-1", "barn", status="pending", activated_at=None)]}), THE_BARNS),
    "staff, leave to view the ledger": (_staff(rows={"horse_access_grants": [
        _lease("u-1", "barn", grant_type="ledger_view")]}), THE_BARNS),
    "staff, a guardian until earlier": (_staff(named={"owner_id": "u-ward"}, rows=_ward(
        "u-1", "barn", status="revoked", revoked_at=THEN, revoked_reason="custody_change")), THE_BARNS),
    "not staff, the horse sold": (_staff(named={"owner_user_id": "u-2"}, role="horse_owner"), GONE),
    "staff at another barn": (_staff(barn_id="home", rows=_member("horse_owner")), GONE),
    "staff here by a second membership": (_staff(barn_id="home", role="horse_owner", rows=_member("groom")), THE_BARNS),
    "staff here once approved": (_staff(barn_id="home", role="horse_owner", rows=_member(
        "groom", role_status="pending_review")), GONE),
    "staff here by the copy of a home barn they have left": (_staff(barn_id="home", role="horse_owner", rows=_member(
        "groom", source="users_mirror")), GONE),
    "staff here until earlier": (_staff(barn_id="home", role="horse_owner", rows=_member(
        "groom", membership_status="ended", ended_at=THEN, updated_at=SOON)), GONE),
}


@pytest.mark.parametrize("case", OLDER, ids=[name.replace(" ", "-").replace(",", "") for name in OLDER])
def test_the_deletion_and_the_hourly_pass_answer_an_older_request_the_same(case):
    (over, named, rows), left = OLDER[case]

    async def check(db):
        person = {**barn_requests.LEE, **over}
        sam = {"id": "u-2", "email": "sam@example.test", "full_name": "Sam Stays", "role": "horse_owner"}
        await db.users.insert_many([dict(person), {**sam, "barn_id": "barn", "account_status": "active"}])
        await db.horses.insert_one(_horse("barn", **named))
        for collection, found in rows.items():
            await db[collection].insert_many([dict(row) for row in found])
        await db[REQUESTS].insert_one(barn_requests._request("in-place", horse_id=HORSE))
        await al.anonymize_and_deactivate_user(db, person, performed_by=person)
        # What the person held has ended by now, and this one arrived while that was happening.
        assert await db.horse_access_grants.count_documents(
            {"grantee_user_id": "u-1", "status": {"$in": ["active", "pending"]}, "grant_type": "lessee"}) == 0
        assert await db.guardian_links.count_documents({"guardian_user_id": "u-1", "status": "active"}) == 0
        await db[REQUESTS].insert_one(barn_requests._request("arrived-late", horse_id=HORSE))
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (1, 1, 0)
        answers = {row["id"]: _left(row) async for row in db[REQUESTS].find({})}
        assert answers == {"in-place": left, "arrived-late": left}
    run_db(check)


@pytest.mark.parametrize("horse_id", [None, "h-unknown"], ids=["none-named", "no-longer-there"])
def test_staffs_older_request_about_no_horse_we_know_is_the_barns(horse_id):
    async def check(db):
        person = {**barn_requests.LEE, "role": "trainer", "barn_id": "barn"}
        await db.users.insert_one(dict(person))
        await db[REQUESTS].insert_one(barn_requests._request(horse_id=horse_id))
        await al.anonymize_and_deactivate_user(db, person, performed_by=person)
        assert _left(await db[REQUESTS].find_one({})) == THE_BARNS
    run_db(check)


def test_a_lease_the_deletion_ended_is_told_from_one_that_ended_before_it():
    moment = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)

    async def check(db):
        for over, stood in (
                ({"revoked_at": moment.isoformat()}, True),
                ({"revoked_at": (moment + timedelta(hours=1)).isoformat()}, True),
                ({"revoked_at": (moment - timedelta(seconds=1)).isoformat()}, False),
                ({"revoked_at": None}, False),
                ({"revoked_at": moment.isoformat(), "activated_at": None}, False),
                ({"revoked_at": (moment + timedelta(hours=1)).isoformat(), "held_at": THEN}, False),
                ({"revoked_at": moment.isoformat(), "ends_at": moment.isoformat()}, False),
                ({"status": "expired", "ends_at": (moment + timedelta(hours=1)).isoformat()}, True),
                ({"status": "held_for_new_owner_review"}, False)):
            await db[leasee_grants.COLLECTION].delete_many({})
            await db[leasee_grants.COLLECTION].insert_one(_lease("u-1", "barn", **{"status": "revoked", **over}))
            assert await leasee_grants.lease_stood(db, "u-1", HORSE, moment) is stood, over
            assert await leasee_grants.lease_stood(db, "u-2", HORSE, moment) is False
            assert await leasee_grants.lease_stood(db, "u-1", "h-other", moment) is False
    run_db(check)
