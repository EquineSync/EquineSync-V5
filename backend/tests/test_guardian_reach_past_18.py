"""Turning 18 PR 2 (#1672, the lead's 7907057020): a parent whose guardian link was kept past 18 keeps the places they
reach as a guardian of a minor:
- the horse family's shared helpers (care_item_instructions, leasee_grants);
- owner updates (owner_update_readers.guardian_minors);
- the tack list and Recurring orders (guardian_lists).

The adult rider keeps acting for themselves too.

Left as they are, by the lead's ruling:
- accepting a transfer of ownership (leasee_grants.stands_for_owner);
- the agreements a guardian makes for a child (an emergency care clause's approval: guardian_wards_on_horse).

contact_blocks._guardian_payer_now already reads no link for an adult, so it's pinned, not changed.

Synthetic people only. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import care_item_instructions as cii
from core import contact_blocks
from core import leasee_grants as grants
from core import owner_update_readers
from core.auth import create_token

import test_ff28_r008_contact_blocks as cb
from test_ff28_r008_contact_blocks import switched_on  # noqa: F401  (the contact-blocks switch)

BARN = "barn_g18"
USERS = {"parent_g18": "parent", "rider_g18": "horse_owner", "kid_g18": "horse_owner", "other_g18": "parent"}
PARENT = {"id": "parent_g18", "role": "parent", "barn_id": BARN}
RIDER = {"id": "rider_g18", "role": "horse_owner", "barn_id": BARN}
OTHER = {"id": "other_g18", "role": "parent", "barn_id": BARN}
SCOPES = ["COMMUNICATION", "RELATIONSHIP_ADMINISTRATION", "DOCUMENT_SIGNATURE", "BILLING_PAYMENT"]
PAST = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
TACK = "/api/owner-tack"
ORDERS = "/api/recurring-orders"
FOR_RIDER = {"for_user_id": "rider_g18"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def world(isolated_app_database):
    """A rider who has turned 18 and owns Comet, with their parent's link kept; and the same parent's 15-year-old, who
    owns Pip. other_g18 is nobody's guardian."""
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Turning 18 Barn", "status": "active"})
    ages = {"rider_g18": {"minor_status": "adult", "student_profile_id": "sp_g18"},
            "kid_g18": {"minor_status": "minor_13_to_17", "student_profile_id": "sp_kid18"}}
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             **ages.get(uid, {"minor_status": "adult"})})
    db.student_profiles.insert_many([
        {"id": "sp_g18", "barn_id": BARN, "minor_status": "adult", "user_id": "rider_g18", "status": "active"},
        {"id": "sp_kid18", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": "kid_g18",
         "status": "active"}])
    db.guardian_links.insert_many([
        {"id": "gl_g18", "barn_id": BARN, "guardian_user_id": "parent_g18", "student_profile_id": "sp_g18",
         "status": "active", "authority_scopes": SCOPES},
        {"id": "gl_kid18", "barn_id": BARN, "guardian_user_id": "parent_g18", "student_profile_id": "sp_kid18",
         "status": "active", "authority_scopes": SCOPES}])
    db.horses.insert_many([{"id": "h_g18", "barn_id": BARN, "name": "Comet", "owner_user_id": "rider_g18"},
                           {"id": "h_kid18", "barn_id": BARN, "name": "Pip", "owner_user_id": "kid_g18"}])
    return db


@pytest.fixture
def lists_on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack,tack_recommendations,consumable_recommendations")


def _motor(db, call):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    return asyncio.run(run())


def _horse(m, horse_id):
    return m.horses.find_one({"id": horse_id}, {"_id": 0})


# --- the horse family ------------------------------------------------------------------------------------------------

def test_a_parent_whose_link_was_kept_stands_on_the_owner_side_of_the_adult_riders_horse(world):
    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) == cii.OWNER_SIDE_GUARDIAN
        assert await cii.speaks_for_horse(m, PARENT, comet, BARN) is True
        assert await cii.guardian_of_minor_owner(m, PARENT, comet, BARN) is True
        assert await cii.guardian_of_minor_owner(m, PARENT, comet, BARN, known_only=True) is True
        assert await cii.guarded_minor_owner_ids(m, PARENT, comet, BARN) == ["rider_g18"]
        assert await cii.guardian_horse_ids(m, PARENT, BARN) == ["h_g18", "h_kid18"]
        assert await grants.may_write_as_owner(m, PARENT, comet) is True
        assert await grants.owner_standing(m, PARENT, comet) == (True, True)       # acts for access grants too
        await cii._require_owner_side(m, PARENT, comet, BARN)                        # acts: no refusal
        # The adult rider acts for themselves too.
        assert await cii.owner_side_basis(m, RIDER, comet, BARN) == cii.OWNER_SIDE_OWNER
        assert await grants.may_write_as_owner(m, RIDER, comet) is True
        assert await grants.owner_standing(m, RIDER, comet) == (True, True)
        # Nobody else gains anything.
        assert await cii.owner_side_basis(m, OTHER, comet, BARN) is None
        assert await grants.may_write_as_owner(m, OTHER, comet) is False
        assert await cii.guardian_horse_ids(m, OTHER, BARN) == []
    _motor(world, check)


def test_with_known_minor_guardians_on_the_kept_link_still_counts_and_no_age_is_asked_for(world, monkeypatch):
    """HLC_FEATURES=known_minor_guardians leaves out a ward of unknown age. A rider recorded as an adult isn't one."""
    monkeypatch.setenv("HLC_FEATURES", "known_minor_guardians")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) == cii.OWNER_SIDE_GUARDIAN
        assert await cii.guardian_horse_ids(m, PARENT, BARN) == ["h_g18", "h_kid18"]
        assert await cii.wards_waiting_on_an_age(m, PARENT, BARN) == []
    _motor(world, check)


ENDED = {
    "revoked": {"status": "revoked"},
    "suspended": {"suspended": True},
    "disputed": {"disputed": True},
    "expired": {"expires_at": PAST},
    "no_scopes": {"authority_scopes": []},
    "other_barn": {"barn_id": "barn_g18_other"},
}


@pytest.mark.parametrize("state", sorted(ENDED))
def test_a_link_that_no_longer_stands_gives_the_parent_nothing_on_the_adult_riders_horse(world, state):
    world.guardian_links.update_one({"id": "gl_g18"}, {"$set": ENDED[state]})

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) is None, state
        assert await grants.may_write_as_owner(m, PARENT, comet) is False, state
        assert await cii.guardian_horse_ids(m, PARENT, BARN) == ["h_kid18"], state
        assert await grants.may_write_as_owner(m, RIDER, comet) is True, state      # the rider is unaffected
    _motor(world, check)


def test_a_parent_withheld_by_a_protected_report_gets_nothing_on_the_adult_riders_horse(world, monkeypatch):
    async def withheld(db, student_profile_id):
        return {"parent_g18"} if student_profile_id == "sp_g18" else set()
    monkeypatch.setattr("core.safeguarding.guardian_notice_exceptions", withheld)

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) is None
        assert await grants.may_write_as_owner(m, PARENT, comet) is False
        assert await cii.guardian_horse_ids(m, PARENT, BARN) == ["h_kid18"]
    _motor(world, check)


def test_a_rider_of_unknown_age_is_still_found_as_a_minor_and_nobody_is_listed_twice(world):
    """The kept-link path adds only adults: a rider the barn has no age for stays on the minors' path, once."""
    world.users.update_one({"id": "kid_g18"}, {"$unset": {"minor_status": ""}})
    world.student_profiles.update_one({"id": "sp_kid18"}, {"$set": {"minor_status": "unknown"}})

    async def check(m):
        pip = await _horse(m, "h_kid18")
        guarded, _records, _people = await cii._minor_owners(m, pip, BARN)
        assert [(g["user_id"], g.get("adult_ward", False)) for g in guarded] == [("kid_g18", False)]
        comet = await _horse(m, "h_g18")
        guarded, _records, _people = await cii._minor_owners(m, comet, BARN)
        assert [(g["user_id"], g["adult_ward"], g["guardian_user_ids"]) for g in guarded] == [
            ("rider_g18", True, ["parent_g18"])]
    _motor(world, check)


@pytest.mark.parametrize("way", ["the account names the profile", "the profile names the account", "a rider row"])
def test_the_kept_link_is_found_however_the_profile_names_the_rider(world, way):
    """The places a profile is read from for a person: the profile their account names, one that names them, or a rider
    row joining the two. The account records its own age (adult) in each."""
    if way != "the account names the profile":
        world.users.update_one({"id": "rider_g18"}, {"$unset": {"student_profile_id": ""}})
    if way != "the profile names the account":
        world.student_profiles.update_one({"id": "sp_g18"}, {"$unset": {"user_id": ""}})
    if way == "a rider row":
        world.riders.insert_one({"id": "r_g18", "barn_id": BARN, "user_id": "rider_g18", "student_profile_id": "sp_g18",
                                 "minor_status": "adult"})

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) == cii.OWNER_SIDE_GUARDIAN, way
        # Owner updates keep the lead's rule of 3 Nov: a rider row alone never makes someone recorded as an adult a
        # ward (a mis-keyed legacy row fails toward privacy).
        expected = {"kid_g18": "kid_g18"} if way == "a rider row" else {"kid_g18": "kid_g18", "rider_g18": "rider_g18"}
        assert await owner_update_readers.guardian_minors(m, PARENT) == expected, way
    _motor(world, check)


def test_the_adult_ward_list_holds_adults_with_a_link_only(world):
    from core.minor_communication import resolve_adult_wards

    async def check(m):
        found = await resolve_adult_wards(m, barn_id=BARN, user_ids=["kid_g18", "rider_g18", "other_g18", "nobody"])
        assert [(w["user_id"], w["student_profile_id"], w["rule"], w["adult_ward"]) for w in found] == [
            ("rider_g18", "sp_g18", "direct", True)]
        assert found[0]["guardian_user_ids"] == ["parent_g18"]
        await m.guardian_links.update_one({"id": "gl_g18"}, {"$set": {"status": "revoked"}})
        ended = await resolve_adult_wards(m, barn_id=BARN, user_ids=["rider_g18"])
        assert [(w["user_id"], w["guardian_user_ids"]) for w in ended] == [("rider_g18", [])]   # listed, nobody stands
        await m.guardian_links.delete_many({"student_profile_id": "sp_g18"})
        assert await resolve_adult_wards(m, barn_id=BARN, user_ids=["rider_g18"]) == []
    _motor(world, check)


def test_a_store_with_no_accounts_or_links_has_no_adult_ward():
    """Some stores (tests' in-memory ones) have no users, riders or guardian_links: that's no ward, never an error."""
    from core.minor_communication import resolve_adult_wards
    from test_rf11_property_location_map_community_help import _FakeDB

    async def check():
        try:
            return await resolve_adult_wards(_FakeDB(), barn_id="barn-1", user_ids=["owner-1", "manager-1"])
        except Exception as exc:  # noqa: BLE001 - the pin is that nothing is raised
            return exc
    assert asyncio.run(check()) == []


def test_an_ended_rider_account_is_nobodys_ward(world):
    world.users.update_one({"id": "rider_g18"}, {"$set": {"account_status": "deleted", "deleted_at": PAST}})

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) is None
    _motor(world, check)


def test_accepting_a_transfer_keeps_todays_answer_for_an_adult_owner(world):
    """The lead (7907057020): leasee_grants.stands_for_owner, which an acceptance reads, is unchanged until a product
    answer. Reading the transfer (routes/horse_transfers._guards_the_horse, guardian_of_minor_owner) does follow the
    kept link: see the first test."""
    async def check(m):
        assert await grants.stands_for_owner(m, PARENT, "rider_g18", BARN) is False
        assert await grants.stands_for_owner(m, RIDER, "rider_g18", BARN) is True
        assert await grants.stands_for_owner(m, PARENT, "kid_g18", BARN) is True     # a minor's guardian, as before
    _motor(world, check)


def test_an_emergency_care_clause_is_still_the_adult_riders_own_to_approve(world):
    """Agreements stay out of scope (the lead, 7907057020): a guardian approves a clause for a child only."""
    async def check(m):
        scope = "DOCUMENT_SIGNATURE"
        assert await cii.guardian_wards_on_horse(m, PARENT, await _horse(m, "h_g18"), BARN, guardian_scope=scope) == []
        assert await cii.guardian_wards_on_horse(m, PARENT, await _horse(m, "h_kid18"), BARN,
                                                 guardian_scope=scope) == ["kid_g18"]
    _motor(world, check)


def test_member_sharing_reads_and_changes_for_the_adult_rider_through_the_kept_link(client, world):
    listed = client.get("/api/horses/member-sharing", headers=h("parent_g18"))
    assert listed.status_code == 200, listed.text
    assert sorted(row["horse_id"] for row in listed.json()) == ["h_g18", "h_kid18"]
    assert client.get("/api/horses/h_g18/member-sharing", headers=h("parent_g18")).status_code == 200
    changed = client.put("/api/horses/h_g18/member-sharing", headers=h("parent_g18"), json={"care": True})
    assert changed.status_code == 200, changed.text
    assert world.horses.find_one({"id": "h_g18"})["member_sharing"]["care"] is True
    assert client.put("/api/horses/h_g18/member-sharing", headers=h("rider_g18"),
                      json={"care": False}).status_code == 200                   # the rider decides too
    # Without the link: nothing.
    world.guardian_links.update_one({"id": "gl_g18"}, {"$set": {"status": "revoked"}})
    listed = client.get("/api/horses/member-sharing", headers=h("parent_g18")).json()
    assert [row["horse_id"] for row in listed] == ["h_kid18"]
    assert client.get("/api/horses/h_g18/member-sharing", headers=h("parent_g18")).status_code == 404
    refused = client.put("/api/horses/h_g18/member-sharing", headers=h("parent_g18"), json={"care": True})
    assert refused.status_code == 404
    assert world.horses.find_one({"id": "h_g18"})["member_sharing"]["care"] is False


# --- until the rider takes over the billing (the lead on #2233, 8028332064) ------------------------------------------

TAKEN_OVER = {"id": "br-rider", "barn_id": BARN, "status": "active", "payer_user_id": "rider_g18",
              "student_profile_id": "sp_g18", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01"}


def test_once_the_rider_takes_over_the_billing_the_parent_no_longer_counts(client, world, lists_on):
    """rider_billing.guardian_stops: the rider has accepted paying for themselves and the parent pays nothing."""
    world.billing_responsibilities.insert_one(dict(TAKEN_OVER))

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) is None
        assert await grants.may_write_as_owner(m, PARENT, comet) is False
        assert await grants.owner_standing(m, PARENT, comet) == (False, False)
        assert await cii.guardian_horse_ids(m, PARENT, BARN) == ["h_kid18"]
        assert await owner_update_readers.guardian_minors(m, PARENT) == {"kid_g18": "kid_g18"}
        assert await grants.may_write_as_owner(m, RIDER, comet) is True          # the rider acts for themselves
        pip = await _horse(m, "h_kid18")
        assert await cii.owner_side_basis(m, PARENT, pip, BARN) == cii.OWNER_SIDE_GUARDIAN   # a minor: unchanged
    _motor(world, check)
    assert client.get(TACK, params=FOR_RIDER, headers=h("parent_g18")).status_code == 403
    assert client.get(f"{TACK}/capabilities", headers=h("parent_g18")).json()["managed_minors"] == [
        {"user_id": "kid_g18", "name": "kid_g18"}]


def test_a_parent_who_still_pays_part_still_counts(client, world, lists_on):
    world.billing_responsibilities.insert_many([dict(TAKEN_OVER),
                                                {**TAKEN_OVER, "id": "br-parent", "payer_user_id": "parent_g18"}])

    async def check(m):
        comet = await _horse(m, "h_g18")
        assert await cii.owner_side_basis(m, PARENT, comet, BARN) == cii.OWNER_SIDE_GUARDIAN
        assert await grants.may_write_as_owner(m, PARENT, comet) is True
        assert await owner_update_readers.guardian_minors(m, PARENT) == {"kid_g18": "kid_g18", "rider_g18": "rider_g18"}
    _motor(world, check)
    assert client.get(TACK, params=FOR_RIDER, headers=h("parent_g18")).status_code == 200


# --- owner updates ---------------------------------------------------------------------------------------------------

def test_owner_updates_still_reach_the_parent_for_the_adult_rider(world):
    async def check(m):
        assert await owner_update_readers.guardian_minors(m, PARENT) == {"kid_g18": "kid_g18", "rider_g18": "rider_g18"}
        assert await owner_update_readers.guardian_minors(m, OTHER) == {}
    _motor(world, check)


def test_owner_updates_need_the_communication_scope_on_the_kept_link(world):
    world.guardian_links.update_one({"id": "gl_g18"}, {"$set": {"authority_scopes": ["BILLING_PAYMENT"]}})

    async def check(m):
        assert await owner_update_readers.guardian_minors(m, PARENT) == {"kid_g18": "kid_g18"}
    _motor(world, check)


# --- the tack list and Recurring orders ------------------------------------------------------------------------------

def test_the_parent_still_manages_the_adult_riders_tack_list_and_the_rider_changes_it_too(client, world, lists_on):
    caps = client.get(f"{TACK}/capabilities", headers=h("parent_g18")).json()
    assert caps["managed_minors"] == [{"user_id": "kid_g18", "name": "kid_g18"},
                                      {"user_id": "rider_g18", "name": "rider_g18"}]
    made = client.post(TACK, params=FOR_RIDER, headers=h("parent_g18"),
                       json={"request_id": "g18-tack-1", "name": "Jumping saddle", "category": "saddle"})
    assert made.status_code == 200, made.text
    assert world.owner_tack_items.find_one({"id": made.json()["id"]})["owner_user_id"] == "rider_g18"
    assert [i["name"] for i in client.get(TACK, params=FOR_RIDER, headers=h("parent_g18")).json()] == ["Jumping saddle"]
    # The adult rider's own list is theirs to change.
    assert client.get(f"{TACK}/capabilities", headers=h("rider_g18")).json()["read_only"] is False
    own = client.post(TACK, headers=h("rider_g18"),
                      json={"request_id": "g18-tack-2", "name": "Bridle", "category": "bridle"})
    assert own.status_code == 200, own.text
    assert sorted(i["name"] for i in client.get(TACK, headers=h("rider_g18")).json()) == ["Bridle", "Jumping saddle"]
    assert client.get(ORDERS, params=FOR_RIDER, headers=h("parent_g18")).status_code == 200


def test_without_a_kept_link_nobody_reads_the_adult_riders_list(client, world, lists_on):
    world.guardian_links.update_one({"id": "gl_g18"}, {"$set": {"status": "revoked"}})
    assert client.get(TACK, params=FOR_RIDER, headers=h("parent_g18")).status_code == 403
    assert client.get(ORDERS, params=FOR_RIDER, headers=h("parent_g18")).status_code == 403
    assert client.get(f"{TACK}/capabilities", headers=h("parent_g18")).json()["managed_minors"] == [
        {"user_id": "kid_g18", "name": "kid_g18"}]
    assert client.get(TACK, params=FOR_RIDER, headers=h("other_g18")).status_code == 403


# --- contact blocks: nothing to change -------------------------------------------------------------------------------

def test_a_parent_paying_for_a_rider_who_turned_18_counts_without_a_link_as_before(isolated_app_database,
                                                                                   switched_on):  # noqa: F811
    """For an adult beneficiary the payer's link isn't read (trainer_billing_authority.subject needs a guardian only for
    a minor), so a parent who still pays keeps the trainer unblockable after 18. A minor's payer needs the link."""
    db = cb._seed(isolated_app_database)
    db.users.insert_one({"id": "guardian_p", "email": "guardian_p@example.test", "full_name": "guardian_p",
                         "role": "parent", "barn_id": cb.BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_one({"id": "sp-r", "barn_id": cb.BARN, "linked_user_id": "owner_o",
                                    "minor_status": "adult", "status": "active"})
    db.guardian_links.insert_one({"id": "gl-p", "barn_id": cb.BARN, "guardian_user_id": "guardian_p",
                                  "student_profile_id": "sp-r", "status": "active", "suspended": True,
                                  "authority_scopes": ["BILLING_PAYMENT"]})
    cb._agreement(db, payer="guardian_p", beneficiary={"kind": "student", "id": "sp-r"})
    cb._block(db, "owner_o", "trainer_x")
    assert cb._allowed(db, "trainer_x", "owner_o") is True

    async def check(m):
        adult = await m.student_profiles.find_one({"id": "sp-r"}, {"_id": 0})
        assert await contact_blocks._guardian_payer_now(m, cb.BARN, "guardian_p", "student", adult) is True
        minor = {**adult, "minor_status": "minor_13_to_17"}
        assert await contact_blocks._guardian_payer_now(m, cb.BARN, "guardian_p", "student", minor) is False
    cb._motor(db, check)
