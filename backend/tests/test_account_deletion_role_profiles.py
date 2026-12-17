"""Deleting an account clears the person's details from the profile they filled in for their role, a child's included
(core/account_lifecycle.py; founder, 16 Dec 2026), and leaves a young rider's names withheld from the AI provider
(core/ai_minor_names.py). Which names must stay for that is in test_account_deletion_profile_names.py.

The profile is saved and the account deleted as the screens do it where the route is what matters; the failures and the
hourly pass call the deletion on a fresh database each. Each profile is the one its own route starts a person with.
"""
import pytest

from core import account_lifecycle as al
from core import retention
from core.ai_minor_names import THE_RIDER, barn_minor_names, redactor
from core.billing_workspace import personal_workspace_id
from core.recovery_profiles import SPECS
from routes import (barn_owner_intake, guardian_intake, manager_intake, owner_intake, rider_profile, staff_intake,
                    trainer_intake)
from test_account_deletion_billing import _delete, _deleted, _owner, _plan, stripe  # noqa: F401  (a fixture)
from test_care_editor_recovery import run_db
from test_deletion_preview import _line
from test_legal_hold_blocks_deletion import SUPPORT, _lift, _place

STEP = "role_profiles"
LEE = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}
SAM = {"id": "u-2", "email": "sam@example.com", "full_name": "Sam Stays", "account_status": "active"}
OWN = {"full_name": None, "preferred_name": None, "email": None}
TYPED = {"preferred_name": "Leo", "notes": "Two mares, one retired"}
CONTACT = {"emergency_contact_name": "Kit Moss", "emergency_contact_phone": "555 0142"}
CHILD = {"minor_display_name": "Flip", "minor_birthdate": "2016-04-01", "minor_age_range": "8_12",
         "medical_allergy_notes": "Bee stings"}
# collection -> (the module whose route makes the profile, what the person typed, what a deletion leaves in its place)
PROFILES = {
    "owner_intake_profiles": (owner_intake, TYPED, OWN),
    "barn_owner_intake_profiles": (barn_owner_intake, TYPED, OWN),
    "manager_intake_profiles": (manager_intake, TYPED, OWN),
    "trainer_intake_profiles": (trainer_intake, TYPED, OWN),
    "staff_intake_profiles": (staff_intake, {**TYPED, "emergency_contact_preference": "Call Kit Moss on 555 0142"},
                              {**OWN, "emergency_contact_preference": None}),
    "rider_profiles": (rider_profile, {"preferred_name": "Pip", "goals": "Ride a full course", **CONTACT},
                       dict.fromkeys((*OWN, *CONTACT))),
    "guardian_minor_rider_profiles": (guardian_intake, {"goals": "Ride a full course", **CONTACT, **CHILD},
                                      dict.fromkeys(("guardian_full_name", "guardian_email", *CONTACT, *CHILD))),
}
OWNERS, RIDERS, GUARDIANS = "owner_intake_profiles", "rider_profiles", "guardian_minor_rider_profiles"


def _profile(name, user, **over):
    module, typed, _gone = PROFILES[name]
    return {**module._default_profile(user), **typed, **over}


def _gone(name):
    return PROFILES[name][2]


def _rows(db, name):
    return db[name].find({}, {"_id": 0}).sort("id", 1).to_list(None)


def _told(counts):
    """What the hourly pass says of profiles: still to clear when it looked, cleared, and every step that failed."""
    return counts.get("profiles_open"), counts.get("profiles_cleared"), counts["failed"]


def _sorted(*rows):
    return sorted(rows, key=lambda row: row["id"])


class _NoProfileWrites:
    """The real database, except that the first write to the horse owners' profiles fails."""

    def __init__(self, real):
        self._real, self.failed = real, 0

    def __getitem__(self, name):
        real = self._real[name]
        if name != OWNERS:
            return real

        class _Failing:
            async def update_one(_, *args, **kwargs):
                if not self.failed:
                    self.failed += 1
                    raise RuntimeError("synthetic database failure")
                return await real.update_one(*args, **kwargs)

            def __getattr__(_, attr):
                return getattr(real, attr)
        return _Failing()

    def __getattr__(self, name):
        return self[name]


# ---- what a deletion clears ------------------------------------------------------------------------------------------

def test_a_profile_saved_on_the_screen_loses_the_names_and_address_and_nothing_else(
        client, isolated_app_database, stripe):  # noqa: F811  (the fixture)
    db = isolated_app_database
    user, headers = _owner(client)
    # An owner can save it only once their own workspace has a plan (core/paywall_gate.py), as checkout leaves it.
    plan, workspace = _plan(db, stripe, user, status="trialing"), personal_workspace_id(user)
    db.barns.update_one({"id": workspace}, {"$set": {
        "subscription_id": plan, "account_type": "individual_owner", "billing_scope": "standalone_individual_owner",
        "owner_user_id": user["id"]}}, upsert=True)
    saved = client.patch("/api/owner-intake/profile", headers=headers,
                         json={"preferred_name": "Lee", "notes": "Two mares, one retired"})
    assert saved.status_code == 200, saved.text
    before = db[OWNERS].find_one({"user_id": user["id"]}, {"_id": 0})
    assert (before["full_name"], before["email"]) == ("Lee Leaver", user["email"])
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)
    assert db[OWNERS].find_one({"user_id": user["id"]}, {"_id": 0}) == {**before, **OWN}
    assert not db.users.find_one({"id": user["id"]}).get("deletion_cleanup_incomplete")


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_every_roles_profile_is_cleared_and_another_persons_is_not(name):
    async def check(db):
        await db.users.insert_many([dict(LEE), dict(SAM)])
        mine, theirs = _profile(name, LEE), _profile(name, SAM)
        gone = _gone(name)
        assert all(mine[field] for field in gone) and {"Lee Leaver", "lee@example.com"} <= {mine[f] for f in gone}
        await db[name].insert_many([dict(mine), dict(theirs)])
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert await _rows(db, name) == _sorted({**mine, **gone}, theirs)
    run_db(check)


def test_someone_who_changed_role_has_every_profile_cleared():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        names = (OWNERS, RIDERS, GUARDIANS)
        rows = {name: _profile(name, LEE) for name in names}
        for name in names:
            await db[name].insert_one(dict(rows[name]))
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        for name in names:
            assert await _rows(db, name) == [{**rows[name], **_gone(name)}], name
    run_db(check)


def test_every_role_profile_the_app_saves_is_checked_above():
    """A new role's profile fails here until it is added to PROFILES, and then above until a deletion clears it."""
    assert {spec["collection"] for spec in SPECS.values()} == set(PROFILES)


def test_every_field_a_screen_saves_about_a_person_is_cleared():
    """A new field with a person's details fails here until it is cleared or named below as staying."""
    stays = {"preferred_contact", "guardian_preferred_contact"}   # by email, phone or app
    for spec in SPECS.values():
        about = {field for field in spec["fields"] if any(
            word in field for word in ("name", "contact", "birthdate", "age_range", "medical"))}
        about -= {"facility_name", "facility_search_name", "primary_horse_name"}   # a barn's or a horse's
        assert about - set(_gone(spec["collection"])) <= stays, spec["collection"]


def test_the_page_says_what_is_cleared_and_what_stays():
    assert _line("removed", "Your full name, preferred name and email address on the profile") == (
        "Your full name, preferred name and email address on the profile you filled in for your role, and any "
        "emergency contact on it. If you are a parent, also your child's name, birthdate, age range and medical or "
        "allergy notes. A line under Kept says when a rider's or a child's name stays.")
    assert _line("kept", "The rest of the profile you filled in") == (
        "The rest of the profile you filled in for your role, such as goals and notes.")
    assert _line("kept", "A name on a rider profile") == (
        "A name on a rider profile, if a barn has that rider, doesn't have them down as an adult, and doesn't have "
        "that name, written the same way, in its own records. This covers your own rider profile and a child's name "
        "you entered as a guardian. It is kept only so that name stays out of what is sent to AI. If you were linked "
        "to more than one child at that barn, a child's name can stay because of any one of them, as your profile "
        "doesn't say which child it means.")


# ---- holds, failures and the hourly pass -----------------------------------------------------------------------------

@pytest.mark.parametrize("name", [OWNERS, RIDERS, GUARDIANS])
def test_a_hold_on_the_profile_refuses_the_deletion_until_it_is_lifted(client, isolated_app_database, name):
    db = isolated_app_database
    user, headers = _owner(client)
    mine = _profile(name, user)
    db[name].insert_one(dict(mine))
    hold = _place(db, record_id=mine["id"], collection=name)
    refused = _delete(client, headers)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE
    assert not _deleted(db, user)
    assert db[name].find_one({"id": mine["id"]}, {"_id": 0}) == mine
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert db[name].find_one({"id": mine["id"]}, {"_id": 0}) == {**mine, **_gone(name)}


def test_a_clear_that_fails_does_not_stop_the_deletion_and_the_hourly_pass_finishes_it():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        mine = _profile(OWNERS, LEE)
        await db[OWNERS].insert_one(dict(mine))
        failing = _NoProfileWrites(db)
        await al.anonymize_and_deactivate_user(failing, LEE, performed_by=LEE)
        assert failing.failed == 1
        left = await db.users.find_one({"id": "u-1"})
        assert left["account_status"] == "deleted" and STEP in left["deletion_cleanup_incomplete"]
        assert await _rows(db, OWNERS) == [mine]
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert _told(counts) == (1, 1, 0)
        assert await _rows(db, OWNERS) == [{**mine, **OWN}]
        assert STEP not in (await db.users.find_one({"id": "u-1"}))["deletion_cleanup_incomplete"]
    run_db(check)


def test_a_recorded_step_with_nothing_left_to_clear_is_taken_off_the_account():
    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted", "deletion_cleanup_incomplete": [STEP, "other"]})
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert _told(counts) == (0, 0, 0)
        assert (await db.users.find_one({"id": "u-1"}))["deletion_cleanup_incomplete"] == ["other"]
    run_db(check)


def test_the_hourly_pass_clears_accounts_deleted_earlier_and_leaves_a_held_one_and_a_live_one():
    """An account deleted before this was built, or a profile first saved while its account was being deleted."""
    async def check(db):
        people = {uid: {**LEE, "id": uid, "email": f"{uid}@example.com"} for uid in ("u-late", "u-held", "u-live")}
        await db.users.insert_many([{**person, "account_status": "active" if uid == "u-live" else "deleted"}
                                    for uid, person in people.items()])
        owners = {uid: _profile(OWNERS, person, id=uid) for uid, person in people.items()}
        parents = {uid: _profile(GUARDIANS, person, id=uid) for uid, person in people.items()}
        await db[OWNERS].insert_many([dict(row) for row in owners.values()])
        await db[GUARDIANS].insert_many([dict(row) for row in parents.values()])
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": "u-held", "collection": OWNERS}, placed_by=SUPPORT)

        async def run(**kw):
            counts = await al.finish_removals_of_deleted_accounts(db, **kw)
            return tuple(counts.get(f"profiles_{k}") for k in ("open", "cleared", "held"))

        async def cleared():
            owner = {row["id"] for row in await _rows(db, OWNERS) if row == {**owners[row["id"]], **OWN}}
            parent = {row["id"] for row in await _rows(db, GUARDIANS)
                      if row == {**parents[row["id"]], **_gone(GUARDIANS)}}
            assert owner == parent
            return owner
        assert await run(apply=False) == (4, 0, 1)
        assert await cleared() == set()
        assert await run() == (4, 2, 1)
        assert await cleared() == {"u-late"}
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await run() == (2, 2, None)
        assert await cleared() == {"u-late", "u-held"}
        assert await run() == (0, 0, None)
        assert await _rows(db, OWNERS) == _sorted(
            {**owners["u-late"], **OWN}, {**owners["u-held"], **OWN}, owners["u-live"])
    run_db(check)


def test_the_hourly_pass_finds_a_profile_with_only_one_of_them_left_and_passes_over_one_with_none():
    async def check(db):
        people = [{**LEE, "id": uid, "account_status": "deleted"}
                  for uid in ("u-address", "u-called", "u-name", "u-none")]
        await db.users.insert_many([dict(person) for person in people])
        address, called, name, none = ({**_profile(OWNERS, person, id=person["id"]), **OWN} for person in people)
        address["email"], called["preferred_name"], name["full_name"] = "lee@example.com", "Leo", "Lee Leaver"
        for field in OWN:
            none.pop(field)   # a row with no such field stays without it
        await db[OWNERS].insert_many([dict(row) for row in (address, called, name, none)])
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert _told(counts) == (3, 3, 0)
        assert await _rows(db, OWNERS) == _sorted(*({**row, **OWN} for row in (address, called, name)), none)
    run_db(check)


def test_a_failure_on_one_account_is_counted_and_the_hourly_pass_goes_on_to_the_next():
    async def check(db):
        for uid in ("u-a", "u-b"):
            await db.users.insert_one({**LEE, "id": uid, "account_status": "deleted"})
            await db[OWNERS].insert_one(_profile(OWNERS, {**LEE, "id": uid}, id=uid))
        counts = await al.finish_removals_of_deleted_accounts(_NoProfileWrites(db))
        assert _told(counts) == (2, 1, 1)
        assert [row["full_name"] for row in await _rows(db, OWNERS)] == ["Lee Leaver", None]
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert _told(counts) == (1, 1, 0)
    run_db(check)


# ---- a young rider's names after a deletion --------------------------------------------------------------------------

READER = {"id": "m-1", "role": "barn_manager", "barn_id": "b_far"}


async def _young_rider(db, **student):
    await db.riders.insert_one({"id": "r-1", "barn_id": "b_far", "full_name": "Philippa Grant",
                                "student_profile_id": "s-1"})
    await db.student_profiles.insert_one({"id": "s-1", "barn_id": "b_far", "display_name": "Philippa", **student})


async def _sent(db, words):
    return redactor(await barn_minor_names(db, READER))(words)


def test_a_child_name_a_guardian_typed_stays_withheld_after_the_guardian_deletes_their_account():
    async def check(db):
        await db.users.insert_one({**LEE, "role": "parent"})
        await _young_rider(db)
        await db.guardian_links.insert_one({"id": "gl-1", "guardian_user_id": "u-1", "student_profile_id": "s-1",
                                            "barn_id": "b_far", "status": "active"})
        mine = _profile(GUARDIANS, LEE)
        await db[GUARDIANS].insert_one(dict(mine))
        assert await _sent(db, "Flip rode the grey.") == f"{THE_RIDER} rode the grey."
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "revoked"
        assert await _rows(db, GUARDIANS) == [{**mine, **_gone(GUARDIANS), "minor_display_name": "Flip"}]
        assert await _sent(db, "Flip rode the grey.") == f"{THE_RIDER} rode the grey."
    run_db(check)


def test_after_a_young_riders_account_is_deleted_their_names_stay_withheld_and_ordinary_words_are_sent():
    async def check(db):
        rider = {**LEE, "role": "rider", "full_name": "Pippa Grant"}
        await db.users.insert_one(dict(rider))
        await _young_rider(db, linked_user_id="u-1")
        await db.rider_profiles.insert_one({**rider_profile._default_profile(rider), "preferred_name": "Pip"})
        said = "The user deleted the entry. Pip and Pippa stayed."
        sent = f"The user deleted the entry. {THE_RIDER} and {THE_RIDER} stayed."
        assert await _sent(db, said) == sent
        await al.anonymize_and_deactivate_user(db, rider, performed_by=rider)
        assert (await db.users.find_one({"id": "u-1"}))["full_name"] == "Deleted User"
        for status in ("deleted", "suspended"):   # until #2058 an admin could suspend a deleted account
            await db.users.update_one({"id": "u-1"}, {"$set": {"account_status": status}})
            assert await _sent(db, said) == sent, status
    run_db(check)
