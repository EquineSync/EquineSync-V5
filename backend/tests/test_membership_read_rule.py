"""Who counts at a barn by membership: every site reads a row the way core/active_barn.py does. A corrected row, whose
barn_id differs from a stale account_id, belongs to its barn_id; a person with two rows there acts by the first, not
whichever matches; a mirror row or a role that isn't active doesn't count (AI's #1063 audit, 3 Nov 2026)."""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from fastapi import HTTPException

from core import (barn_grants, barn_members, barn_staff_end, community_help_v2, delegation, facility_maintenance as fm, horse_moves,
                  staff_offboarding, tack_loans, tack_setups)
from core.tenancy import PRIMARY_BARN_ID
from test_community_help import BARN, MANAGER, RIDER, _capture_audit, _client, _enable_facility, _opt_in, _seeded_db

P = "/api/community-help/programs"
OLD, NEW = "barn_old", "barn_new"


def row(user_id, barn_id, role, **extra):
    return {"id": "m_" + uuid.uuid4().hex[:8], "user_id": user_id, "barn_id": barn_id, "account_id": barn_id,
            "account_type": "facility", "membership_status": "active", "source": "invite", "role": role, **extra}


def corrected(user_id, role):
    return row(user_id, NEW, role, account_id=OLD)


def person(uid, barn_id="barn_home", role="horse_owner", **extra):
    return {"id": uid, "full_name": uid.title(), "barn_id": barn_id, "role": role, "account_status": "active", **extra}


def run(seed):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
        db = client["es_read_rule_" + uuid.uuid4().hex[:10]]
        try:
            return await seed(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


@pytest.mark.usefixtures("_require_mongo")
class TestFacilityMaintenance:
    def test_a_corrected_row_belongs_to_its_barn_id_not_the_stale_account_id(self):
        async def seed(db):
            await db.users.insert_many([person("moved")])
            await db.account_memberships.insert_many([corrected("moved", "barn_manager")])
            return (await fm.barn_principal(db, OLD, "moved"), await fm.barn_principal(db, NEW, "moved"),
                    await fm.barn_principals(db, OLD, ["moved"]), await fm.barn_principals(db, NEW, ["moved"]),
                    await fm._barn_leads(db, OLD), await fm._barn_leads(db, NEW),
                    await fm._current_with_role(db, OLD, "barn_manager"), await fm._current_with_role(db, NEW, "barn_manager"))
        old, new, olds, news, old_leads, new_leads, old_role, new_role = run(seed)
        assert old is None and new["role"] == "barn_manager"
        assert olds == {} and news["moved"]["role"] == "barn_manager"
        assert old_leads == [] and new_leads == ["moved"]
        assert old_role == [] and new_role == [{"user_id": "moved", "name": "Moved"}]

    def test_a_row_with_no_barn_id_is_placed_by_its_account_id(self):
        async def seed(db):
            await db.users.insert_many([person("legacy")])
            await db.account_memberships.insert_many([row("legacy", None, "barn_manager", account_id=OLD)])
            return await fm.barn_principal(db, OLD, "legacy"), await fm._barn_leads(db, OLD)
        principal, leads = run(seed)
        assert principal["role"] == "barn_manager" and leads == ["legacy"]

    def test_a_person_with_two_rows_acts_by_the_first_at_every_site(self):
        async def seed(db):
            await db.users.insert_many([person("two")])
            await db.account_memberships.insert_many([row("two", OLD, "rider"), row("two", OLD, "barn_manager")])
            return (await fm.barn_principal(db, OLD, "two"), await fm.barn_principals(db, OLD, ["two"]),
                    await fm._barn_leads(db, OLD), await fm._current_with_role(db, OLD, "barn_manager"))
        one, many, leads, holders = run(seed)
        assert one["role"] == "rider" and many["two"]["role"] == "rider"
        assert leads == [] and holders == []

    def test_a_role_that_is_not_active_is_passed_over_for_the_next_row(self):
        async def seed(db):
            await db.users.insert_many([person("pending"), person("only_pending")])
            await db.account_memberships.insert_many([
                row("pending", OLD, "barn_manager", role_status="pending_review"), row("pending", OLD, "groom"),
                row("only_pending", OLD, "barn_manager", role_status="suspended")])
            return (await fm.barn_principal(db, OLD, "pending"), await fm.barn_principal(db, OLD, "only_pending"),
                    await fm.barn_principals(db, OLD, ["pending", "only_pending"]), await fm._barn_leads(db, OLD))
        passed_over, refused, many, leads = run(seed)
        assert passed_over["role"] == "groom" and refused is None
        assert sorted(many) == ["pending"] and many["pending"]["role"] == "groom"
        assert leads == []

    def test_a_mirror_row_is_not_membership_and_a_role_less_first_row_stays_refused(self):
        async def seed(db):
            await db.users.insert_many([person("mirror"), person("blank")])
            blank = row("blank", OLD, "barn_manager")
            blank.pop("role")
            await db.account_memberships.insert_many([row("mirror", OLD, "barn_manager", source="users_mirror"), blank,
                                                      row("blank", OLD, "groom")])
            return (await fm.barn_principal(db, OLD, "mirror"), await fm.barn_principal(db, OLD, "blank"),
                    await fm.barn_principals(db, OLD, ["mirror", "blank"]), await fm._barn_leads(db, OLD))
        mirror, blank, many, leads = run(seed)
        assert mirror is None and blank is None and many == {} and leads == []

    @pytest.mark.parametrize("empty", [None, "", "   "], ids=["null", "empty", "spaces"])
    def test_a_null_or_empty_role_is_no_role_and_never_the_home_role(self, empty):
        """Lead, 13 Nov (#1465): a role key that is null, empty or only spaces used to pass `if not membership` and
        `"role" in m`, and then took the home role (here barn_manager) in the other barn. It is no role, as a missing
        key is: the person is refused, and a later row with a role does not rescue the first (the read path's rule)."""
        async def seed(db):
            await db.users.insert_many([person("home_mgr", role="barn_manager"), person("solo", role="barn_manager")])
            await db.account_memberships.insert_many([row("home_mgr", OLD, empty), row("home_mgr", OLD, "groom"),
                                                      row("solo", OLD, empty)])
            return (await fm.barn_principal(db, OLD, "home_mgr"), await fm.barn_principal(db, OLD, "solo"),
                    await fm.barn_principals(db, OLD, ["home_mgr", "solo"]))
        first, solo, many = run(seed)
        assert first is None and solo is None and many == {}

    def test_a_role_held_in_the_other_barn_is_that_role_never_the_home_role(self):
        async def seed(db):
            await db.users.insert_many([person("guest", role="barn_manager")])
            await db.account_memberships.insert_many([row("guest", OLD, " rider ")])
            return await fm.barn_principal(db, OLD, "guest"), await fm.barn_principals(db, OLD, ["guest"])
        one, many = run(seed)
        assert one["role"] == "rider" and many["guest"]["role"] == "rider"

    def test_leads_at_the_primary_barn_include_a_home_row_with_no_barn_id(self):
        async def seed(db):
            await db.users.insert_many([person("old_lead", None, "barn_owner")])
            return await fm._barn_leads(db, PRIMARY_BARN_ID), await fm._current_with_role(db, PRIMARY_BARN_ID, "barn_owner")
        leads, holders = run(seed)
        assert leads == ["old_lead"] and holders == [{"user_id": "old_lead", "name": "Old_Lead"}]

    def test_a_closed_account_or_suspended_role_is_no_default_contact_or_lead(self):
        async def seed(db):
            await db.users.insert_many([person("closed", OLD, "barn_manager", account_status="closed"),
                                        person("held", OLD, "barn_manager", role_status="suspended")])
            return await fm._barn_leads(db, OLD), await fm._current_with_role(db, OLD, "barn_manager")
        assert run(seed) == ([], [])

    def test_a_home_member_is_unchanged_and_a_second_barn_guest_still_counts(self):
        async def seed(db):
            await db.users.insert_many([person("home", OLD, "barn_manager"), person("guest")])
            await db.account_memberships.insert_many([row("guest", OLD, "admin")])
            return await fm._barn_leads(db, OLD), await fm._current_with_role(db, OLD, "admin")
        leads, admins = run(seed)
        assert leads == ["guest", "home"] and admins == [{"user_id": "guest", "name": "Guest"}]


@pytest.mark.usefixtures("_require_mongo")
def test_members_among_named_people_reads_only_them():
    async def seed(db):
        await db.users.insert_many([person("a", OLD, "rider"), person("b", OLD, "rider"), person("c")])
        await db.account_memberships.insert_many([row("c", OLD, "rider")])
        return (await barn_members.members(db, OLD, ["rider"], only=["a", "c"]),
                await barn_members.members(db, OLD, ["rider"], only=[]))
    assert run(seed) == ({"a": "rider", "c": "rider"}, {})


@pytest.mark.usefixtures("_require_mongo")
def test_the_first_row_is_the_oldest_and_an_empty_barn_id_reads_the_account_id():
    async def seed(db):
        await db.account_memberships.insert_many([row("two", OLD, "groom", _id=2), row("two", OLD, "rider", _id=1),
                                                  row("blank", "", "rider", account_id=OLD)])
        return await barn_members.first_rows(db, OLD)
    assert run(seed) == {"two": {"role": "rider"}, "blank": {"role": "rider"}}


@pytest.mark.usefixtures("_require_mongo")
class TestTack:
    """tack_loans.barn_members (anyone here) and tack_setups.barn_riders (riders here)."""

    @staticmethod
    def read(seed_rows, *people, barn=OLD, reader=tack_loans.barn_members):
        async def seed(db):
            await db.users.insert_many(list(people))
            if seed_rows:
                await db.account_memberships.insert_many(seed_rows)
            return await reader(db, barn)
        return run(seed)

    @pytest.mark.parametrize("reader", [tack_loans.barn_members, tack_setups.barn_riders], ids=["loans", "setups"])
    def test_a_corrected_row_belongs_to_its_barn_id_not_the_stale_account_id(self, reader):
        rows = [corrected("moved", "rider")]
        assert self.read(rows, person("moved"), reader=reader) == {}
        assert self.read(rows, person("moved"), barn=NEW, reader=reader) == {"moved": "Moved"}

    def test_a_loan_refuses_someone_whose_only_row_here_was_corrected_away(self):
        async def seed(db):
            await db.users.insert_many([person("moved")])
            await db.account_memberships.insert_many([corrected("moved", "rider")])
            with pytest.raises(HTTPException) as refused:
                await tack_loans._member(db, OLD, "moved", "holder_user_id")
            return refused.value.status_code
        assert run(seed) == 422

    def test_a_loan_member_with_two_rows_is_read_by_the_first(self):
        def roleless(**extra):
            return {k: v for k, v in row("two", OLD, "x", **extra).items() if k != "role"}
        assert self.read([roleless(_id=1), row("two", OLD, "rider", _id=2)], person("two")) == {}
        pending_first = [row("two", OLD, "rider", role_status="pending_review", _id=1), roleless(_id=2)]
        assert self.read(pending_first, person("two")) == {}                               # passed over: the next row decides

    def test_a_rider_with_two_rows_is_read_by_the_first(self):
        assert self.read([row("two", OLD, "groom"), row("two", OLD, "rider")], person("two"),
                         reader=tack_setups.barn_riders) == {}
        assert self.read([row("two", OLD, "rider"), row("two", OLD, "groom")], person("two"),
                         reader=tack_setups.barn_riders) == {"two": "Two"}
        assert self.read([row("two", OLD, "groom", role_status="pending_review"), row("two", OLD, "rider")], person("two"),
                         reader=tack_setups.barn_riders) == {"two": "Two"}                 # a non-active row is passed over

    @pytest.mark.parametrize("reader", [tack_loans.barn_members, tack_setups.barn_riders], ids=["loans", "setups"])
    def test_a_mirror_row_a_role_that_is_not_active_or_a_closed_account_counts_for_nothing(self, reader):
        rows = [row("mirror", OLD, "rider", source="users_mirror"), row("pending", OLD, "rider", role_status="pending_review"),
                row("closed", OLD, "rider"), row("held", OLD, "rider"), row("kept", OLD, "rider")]
        assert self.read(rows, person("mirror"), person("pending"), person("closed", account_status="closed"),
                         person("held", role_status="suspended"), person("kept"), reader=reader) == {"kept": "Kept"}

    def test_at_their_home_barn_the_home_role_decides_a_rider_and_the_primary_barn_counts_a_blank_home(self):
        at_home = [person("groom", OLD, "groom"), person("rider", OLD, "rider")]
        assert self.read([row("groom", OLD, "rider")], *at_home, reader=tack_setups.barn_riders) == {"rider": "Rider"}
        assert self.read([], *at_home) == {"groom": "Groom", "rider": "Rider"}
        assert self.read([], person("old", None, "rider"), barn=PRIMARY_BARN_ID) == {"old": "Old"}

    def test_any_role_reads_only_the_named_people_and_a_home_account_with_no_role_holds_none(self):
        async def seed(db):
            await db.users.insert_many([person("a", OLD, "groom"), person("b", OLD, "rider"), person("c"),
                                        person("none", OLD, None)])
            await db.account_memberships.insert_many([row("c", OLD, "rider")])
            return (await barn_members.members(db, OLD, barn_members.ANY_ROLE, only=["a", "c", "none"]),
                    await barn_members.members(db, OLD, barn_members.ANY_ROLE, only=[]))
        assert run(seed) == ({"a": "groom", "c": "rider"}, {})

    def test_management_shares_a_setup_with_a_rider_here_by_membership_not_one_who_was_corrected_away(self):
        async def seed(db):
            await db.users.insert_many([person("guest"), person("moved")])
            await db.account_memberships.insert_many([row("guest", OLD, "rider"), corrected("moved", "rider")])
            return await tack_setups.shareable_riders(db, {"id": "mgr", "role": "barn_manager"}, OLD, {})
        assert run(seed) == {"guest": "Guest"}

    def test_a_person_with_no_name_reads_as_the_site_says(self):
        guest = {**person("guest"), "full_name": ""}
        assert self.read([row("guest", OLD, "rider")], guest) == {"guest": "Barn member"}
        assert self.read([row("guest", OLD, "rider")], guest, reader=tack_setups.barn_riders) == {"guest": "Rider"}


@pytest.mark.usefixtures("_require_mongo")
class TestHelpReporter:
    """community_help_v2._reporter_in_barn: whether a report can still be approved."""

    @staticmethod
    def reporter(rows, who, barn=OLD):
        async def seed(db):
            await db.account_memberships.insert_many(rows)
            found = await community_help_v2._reporter_in_barn(db, barn, who)
            return found and (found["barn_id"], found["role"])
        return run(seed)

    def test_a_corrected_row_belongs_to_its_barn_id_not_the_stale_account_id(self):
        assert self.reporter([corrected("moved", "rider")], person("moved")) is None
        assert self.reporter([corrected("moved", "rider")], person("moved"), NEW) == (NEW, "rider")

    def test_the_approval_check_says_they_left_the_old_barn(self):
        async def seed(db):
            await db.users.insert_one(person("moved"))
            await db.account_memberships.insert_one(corrected("moved", "rider"))
            return await community_help_v2.reporter_still_eligible(db, OLD, {"reported_by_user_id": "moved"})
        assert "no longer a member" in run(seed)

    def test_a_person_with_two_rows_acts_by_the_first(self):
        assert self.reporter([row("two", OLD, "rider", _id=2), row("two", OLD, "groom", _id=1)], person("two")) == (OLD, "groom")
        passed_over = [row("two", OLD, "groom", role_status="pending_review", _id=1), row("two", OLD, "rider", _id=2)]
        assert self.reporter(passed_over, person("two")) == (OLD, "rider")

    def test_a_row_that_is_not_active_a_mirror_or_a_row_with_no_role_makes_nobody_a_member(self):
        roleless = {k: v for k, v in row("x", OLD, "x").items() if k != "role"}
        for one in (row("x", OLD, "rider", role_status="suspended"), row("x", OLD, "rider", source="users_mirror"), roleless):
            assert self.reporter([one], person("x")) is None

    def test_at_their_home_barn_the_home_role_decides_and_the_primary_barn_counts_a_blank_home(self):
        at_home = person("home", OLD, "groom")
        assert self.reporter([row("home", OLD, "rider")], at_home) == (OLD, "groom")
        assert self.reporter([row("x", NEW, "rider")], person("old", None, "rider"), PRIMARY_BARN_ID) == (None, "rider")


@pytest.mark.usefixtures("_require_mongo")
class TestOffboardingPerson:
    """staff_offboarding._person: every staff row placed here, because apply ends them all (core/barn_staff_end.py)."""

    @staticmethod
    def found(rows, who, barn=OLD):
        async def seed(db):
            await db.users.insert_one(who)
            if rows:
                await db.account_memberships.insert_many(rows)
            try:
                got = await staff_offboarding._person(db, barn, who["id"])
            except HTTPException as refused:
                return refused.status_code
            return got["role"], got["membership_here"], got["current"]
        return run(seed)

    @staticmethod
    def apply_reads(rows, who, barn=OLD):
        async def seed(db):
            if rows:
                await db.account_memberships.insert_many(rows)
            return await barn_staff_end.membership_here(db, who, barn)
        return run(seed)

    def test_a_corrected_row_belongs_to_its_barn_id_not_the_stale_account_id(self):
        assert self.found([corrected("moved", "groom")], person("moved")) == 404
        assert self.apply_reads([corrected("moved", "groom")], person("moved")) is None
        assert self.found([corrected("moved", "groom")], person("moved"), NEW) == ("groom", "second_barn", True)
        assert self.apply_reads([corrected("moved", "groom")], person("moved"), NEW) == "second_barn"

    def test_an_empty_barn_id_reads_the_account_id(self):
        assert self.found([row("blank", "", "groom", account_id=OLD)], person("blank")) == ("groom", "second_barn", True)
        assert self.apply_reads([row("blank", "", "groom", account_id=OLD)], person("blank")) == "second_barn"

    def test_a_person_with_two_rows_is_shown_by_the_staff_row_apply_would_end_even_behind_another_role(self):
        behind = [row("two", OLD, "rider", _id=1), row("two", OLD, "groom", _id=2)]
        assert self.found(behind, person("two")) == ("groom", "second_barn", True)
        assert self.apply_reads(behind, person("two")) == "second_barn"

    def test_an_active_row_wins_over_an_ended_one_and_an_ended_row_alone_is_reported_as_it_stands(self):
        either = [row("two", OLD, "groom", membership_status="ended", _id=1), row("two", OLD, "barn_manager", _id=2)]
        assert self.found(either, person("two")) == ("barn_manager", "second_barn", True)
        assert self.found([row("gone", OLD, "groom", membership_status="ended")], person("gone")) == ("groom", "second_barn", False)

    def test_a_mirror_row_is_not_staff_here_and_the_primary_barn_counts_a_blank_home(self):
        assert self.found([row("mirror", OLD, "groom", source="users_mirror")], person("mirror")) == 404
        assert self.found([], person("old", None, "groom"), PRIMARY_BARN_ID) == ("groom", "home_barn", True)
        assert self.apply_reads([], person("old", None, "groom"), PRIMARY_BARN_ID) == "home_barn"


@pytest.mark.usefixtures("_require_mongo")
class TestEmptyBarnId:
    """A row with barn_id "" is placed by its account_id wherever staff end and a horse move read rows."""

    def test_another_manager_on_such_a_row_means_this_one_is_not_the_last(self):
        async def seed(db, rows):
            await db.users.insert_one(person("other"))
            await db.account_memberships.insert_many(rows)
            return await barn_staff_end._is_last_management(db, {"id": "leaving"}, OLD)
        assert run(lambda db: seed(db, [row("other", "", "barn_manager", account_id=OLD)])) is False
        assert run(lambda db: seed(db, [corrected("other", "barn_manager")])) is True

    def test_a_staff_row_counts_as_working_there(self):
        async def seed(db, rows):
            await db.account_memberships.insert_many(rows)
            return await horse_moves._is_staff_at(db, person("owner"), OLD)
        assert run(lambda db: seed(db, [row("owner", "", "groom", account_id=OLD)])) is True
        assert run(lambda db: seed(db, [corrected("owner", "groom")])) is False


class TestPrograms:
    """The program member list and admission: the route's own fake database, as test_community_help_programs."""

    @pytest.fixture
    def db(self, monkeypatch):
        monkeypatch.setenv("FACILITY_FEATURES", "help_programs")
        _capture_audit(monkeypatch)
        db = _seeded_db()
        self.join_by(db, "invitation")
        return db

    @staticmethod
    def program(db):
        return next(p for p in _client(MANAGER, db).get(P).json()["programs"] if p["scope"] == "facility")

    @classmethod
    def join_by(cls, db, mode):
        assert _client(MANAGER, db).put(f"{P}/rules", json={
            "scope": "facility", "trainer_user_id": None, "version": cls.program(db)["version"], "join_mode": mode}).status_code == 200

    @staticmethod
    def suspend(db, uid):
        next(u for u in db.users.rows if u["id"] == uid)["account_status"] = "suspended"

    @staticmethod
    def admit(db, actor, user_id, action):
        return _client(actor, db).post(f"{P}/admissions", json={"scope": "facility", "trainer_user_id": None,
                                                                "user_id": user_id, "action": action})

    @staticmethod
    def listed(db):
        return {m["id"]: m["role"] for m in _client(MANAGER, db).get(P).json()["members"]}

    @staticmethod
    def guest(db, uid, *rows):
        db.users.rows.append(person(uid, "barn-2", "groom"))
        db.seed("account_memberships", [*db.account_memberships.rows, *rows])

    def test_a_corrected_row_is_no_member_here_and_cannot_be_admitted(self, db):
        self.guest(db, "moved", row("moved", "barn-2", "rider", account_id=BARN))
        assert "moved" not in self.listed(db)
        assert self.admit(db, MANAGER, "moved", "invite").status_code == 422

    def test_a_person_acts_here_by_their_first_row(self, db):
        self.guest(db, "two", row("two", BARN, "groom"), row("two", BARN, "rider"))
        assert "two" not in self.listed(db)
        assert self.admit(db, MANAGER, "two", "invite").status_code == 422

    def test_a_mirror_row_or_a_role_that_is_not_active_admits_nobody(self, db):
        self.guest(db, "mirror", row("mirror", BARN, "rider", source="users_mirror"))
        self.guest(db, "pending", row("pending", BARN, "rider", role_status="pending_review"))
        assert not {"mirror", "pending"} & set(self.listed(db))
        assert self.admit(db, MANAGER, "mirror", "invite").status_code == 422
        assert self.admit(db, MANAGER, "pending", "invite").status_code == 422

    def test_a_guest_is_listed_with_the_role_held_here_and_can_be_admitted(self, db):
        self.guest(db, "guest", row("guest", BARN, "rider"))
        assert self.listed(db)["guest"] == "rider"                                      # groom at home, rider here
        assert self.admit(db, MANAGER, "guest", "invite").status_code == 200

    def test_someone_not_current_is_not_listed_but_can_still_be_taken_out(self, db):
        assert self.admit(db, MANAGER, RIDER["id"], "invite").status_code == 200
        assert self.admit(db, RIDER, RIDER["id"], "accept").status_code == 200
        self.suspend(db, RIDER["id"])
        assert RIDER["id"] not in self.listed(db)
        name = next(u for u in db.users.rows if u["id"] == RIDER["id"])["full_name"]
        assert [(a["user_id"], a["name"]) for a in self.program(db)["admissions"]] == [(RIDER["id"], name)]
        assert self.admit(db, MANAGER, RIDER["id"], "revoke").status_code == 200
        assert self.admit(db, MANAGER, RIDER["id"], "invite").status_code == 422        # and not invited back

    def test_a_request_can_still_be_declined_once_the_person_is_not_current(self, db):
        _enable_facility(db)
        self.join_by(db, "request")
        _opt_in(db, RIDER)
        assert self.admit(db, RIDER, RIDER["id"], "request").status_code == 200
        self.suspend(db, RIDER["id"])
        assert self.admit(db, MANAGER, RIDER["id"], "decline").status_code == 200

    def test_with_no_admission_nobody_outside_the_barn_is_revoked_even_in_an_open_program(self, db):
        self.join_by(db, "open")
        assert self.admit(db, MANAGER, "someone-elsewhere", "revoke").status_code == 422
        assert self.admit(db, MANAGER, "someone-elsewhere", "decline").status_code == 422
        assert db["community_help_admissions"].rows == []

    def test_revoking_someone_not_current_with_community_help_v2_on(self, db, monkeypatch):
        monkeypatch.setenv("FACILITY_FEATURES", "help_programs,community_help_v2")
        assert self.admit(db, MANAGER, RIDER["id"], "invite").status_code == 200
        assert self.admit(db, RIDER, RIDER["id"], "accept").status_code == 200
        self.suspend(db, RIDER["id"])
        assert self.admit(db, MANAGER, RIDER["id"], "revoke").json()["state"] == "revoked"


def staff_row(user_id, role, **extra):
    return row(user_id, OLD, role, **extra)


def manager_at(barn_id):
    return {"id": "mgr", "role": "barn_manager", "barn_id": barn_id, "full_name": "Mgr"}


@pytest.mark.usefixtures("_require_mongo")
class TestBarnGrants:
    @staticmethod
    def trainer(uid="me"):
        return {"id": uid, "role": "trainer", "barn_id": OLD, "full_name": "Me"}

    def test_cover_reaches_a_trainer_who_works_here_by_membership(self):
        async def seed(db):
            await db.users.insert_many([person("guest", role="horse_owner")])
            await db.account_memberships.insert_many([staff_row("guest", "trainer")])
            return await barn_grants.offer_lesson_cover(db, self.trainer(), "guest")
        offer = run(seed)
        assert (offer["grantee_user_id"], offer["grantee_name"], offer["status"]) == ("guest", "Guest", "pending")

    def test_the_role_held_here_decides_not_the_home_role(self):
        async def seed(db):
            await db.users.insert_many([person("groom_here", role="trainer"), person("two", role="trainer"),
                                        person("home", barn_id=OLD, role="trainer")])
            await db.account_memberships.insert_many([staff_row("groom_here", "groom"), staff_row("two", "rider"),
                                                      staff_row("two", "trainer"), staff_row("home", "groom")])
            refused = []
            for uid in ("groom_here", "two", "nobody"):
                with pytest.raises(HTTPException) as caught:
                    await barn_grants._trainer_in_barn(db, self.trainer(), uid)
                refused.append(caught.value.status_code)
            return refused, await barn_grants._trainer_in_barn(db, self.trainer(), "home")
        refused, home = run(seed)
        assert refused == [404, 404, 404] and home["id"] == "home"         # at home the home role decides

    def test_an_ended_or_mirrored_row_gives_no_standing_and_a_suspended_account_stays_a_conflict(self):
        async def seed(db):
            await db.users.insert_many([person("ended"), person("mirror"), person("held", account_status="suspended")])
            await db.account_memberships.insert_many([staff_row("ended", "trainer", membership_status="ended"),
                                                      staff_row("mirror", "trainer", source="users_mirror"),
                                                      staff_row("held", "trainer")])
            codes = {}
            for uid in ("ended", "mirror", "held"):
                with pytest.raises(HTTPException) as caught:
                    await barn_grants._trainer_in_barn(db, self.trainer(), uid)
                codes[uid] = caught.value.status_code
            return codes
        assert run(seed) == {"ended": 404, "mirror": 404, "held": 409}

    def test_a_closed_account_or_suspended_role_is_not_current_staff(self):
        async def seed(db):
            await db.users.insert_many([person("closed", account_status="closed"), person("role_held", role_status="suspended")])
            await db.account_memberships.insert_many([staff_row("closed", "trainer"), staff_row("role_held", "trainer")])
            codes = []
            for uid in ("closed", "role_held"):
                with pytest.raises(HTTPException) as caught:
                    await barn_grants._trainer_in_barn(db, self.trainer(), uid)
                codes.append(caught.value.status_code)
            return codes
        assert run(seed) == [409, 409]

    def test_the_pickers_on_the_screen_list_who_works_here_with_the_role_held_here(self):
        async def seed(db):
            await db.users.insert_many([person("guest", role="horse_owner"), person("home", barn_id=OLD, role="groom"),
                                        person("ended"), person("rider_here", role="trainer"), person("me", barn_id=OLD, role="trainer"),
                                        person("gone", barn_id=OLD, role="trainer", account_status="disabled")])
            await db.account_memberships.insert_many([staff_row("guest", "trainer"), staff_row("rider_here", "rider"),
                                                      staff_row("ended", "trainer", membership_status="ended")])
            return await barn_grants.list_for(db, self.trainer())
        out = run(seed)
        assert sorted((p["id"], p["role"]) for p in out["staff"]) == [("guest", "trainer"), ("home", "groom")]
        assert [(p["id"], p["full_name"]) for p in out["trainers"]] == [("guest", "Guest")]

    def test_invoice_authority_reaches_staff_here_by_membership(self):
        async def seed(db):
            await db.users.insert_many([person("guest_groom"), person("guest_rider")])
            await db.account_memberships.insert_many([staff_row("guest_groom", "groom"), staff_row("guest_rider", "rider")])
            granted = await barn_grants.grant_invoice_authority(db, manager_at(OLD), "guest_groom")
            with pytest.raises(HTTPException) as caught:
                await barn_grants.grant_invoice_authority(db, manager_at(OLD), "guest_rider")
            return granted["status"], caught.value.status_code
        assert run(seed) == ("active", 404)


@pytest.mark.usefixtures("_require_mongo")
class TestTrainerMoves:
    HORSE = {"id": "h1", "barn_id": OLD, "name": "Ace", "owner_id": "own", "trainer_id": "cur"}

    def test_a_trainer_here_by_membership_is_offered_and_can_be_named(self):
        async def seed(db):
            await db.horses.insert_one(dict(self.HORSE))
            await db.users.insert_many([person("guest", role="horse_owner"), person("home", barn_id=OLD, role="trainer"),
                                        person("cur", barn_id=OLD, role="trainer"), person("gone", barn_id=OLD, role="trainer", account_status="disabled"),
                                        person("groom_here", role="trainer"), person("ended", role="trainer")])
            await db.account_memberships.insert_many([staff_row("guest", "trainer"), staff_row("groom_here", "groom"),
                                                      staff_row("ended", "trainer", membership_status="ended")])
            listed = await horse_moves.trainers_for_horse(db, manager_at(OLD), "h1")
            move = await horse_moves.start_trainer_move(db, manager_at(OLD), horse_id="h1", new_trainer_user_id="guest", note=None)
            return listed, move
        listed, move = run(seed)
        assert sorted(t["id"] for t in listed) == ["cur", "guest", "home"]
        assert [t["id"] for t in listed if t["current"]] == ["cur"]
        assert (move["to_trainer_user_id"], move["to_trainer_name"]) == ("guest", "Guest")

    def test_someone_who_is_not_a_current_trainer_here_cannot_be_named(self):
        async def seed(db):
            await db.horses.insert_one(dict(self.HORSE))
            await db.users.insert_many([person("groom_here", role="trainer"), person("ended", role="trainer"),
                                        person("gone", barn_id=OLD, role="trainer", account_status="disabled")])
            await db.account_memberships.insert_many([staff_row("groom_here", "groom"),
                                                      staff_row("ended", "trainer", membership_status="ended")])
            codes = []
            for uid in ("groom_here", "ended", "gone", "nobody"):
                with pytest.raises(HTTPException) as caught:
                    await horse_moves.start_trainer_move(db, manager_at(OLD), horse_id="h1", new_trainer_user_id=uid, note=None)
                codes.append(caught.value.status_code)
            return codes, await db.horse_move_requests.count_documents({})
        assert run(seed) == ([404, 404, 404, 404], 0)


@pytest.mark.usefixtures("_require_mongo")
class TestDelegation:
    DELEGATE = {"id": "dlg", "barn_id": OLD}

    @staticmethod
    def delegation(from_user_id):
        return {"id": "d_" + uuid.uuid4().hex[:8], "barn_id": OLD, "status": "active", "from_user_id": from_user_id, "to_user_id": "dlg",
                "capabilities": ["training:write"], "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00"}

    def test_a_guests_delegation_runs_only_while_their_row_here_does(self):
        async def seed(db):
            await db.users.insert_many([person("guest", role="trainer")])
            guest = staff_row("guest", "trainer")
            await db.account_memberships.insert_one(guest)
            await db.delegations.insert_one(self.delegation("guest"))
            seen = [await delegation.active_delegated_capabilities(db, self.DELEGATE)]
            for status in ("suspended", "active", "ended"):     # suspended pauses, nothing to re-grant; ended stops
                await db.account_memberships.update_one({"id": guest["id"]}, {"$set": {"membership_status": status}})
                seen.append(await delegation.active_delegated_capabilities(db, self.DELEGATE))
            return seen
        assert run(seed) == [["training:write"], [], ["training:write"], []]

    def test_a_blank_barn_is_the_primary_barn_for_the_delegate_and_the_delegator(self):
        async def seed(db):
            await db.users.insert_many([person("blank", barn_id="", role="trainer"), person("unset", barn_id=None, role="trainer")])
            await db.delegations.insert_many([{**self.delegation("blank"), "barn_id": PRIMARY_BARN_ID},
                                              {**self.delegation("unset"), "barn_id": PRIMARY_BARN_ID, "capabilities": ["health:write"]}])
            return [await delegation.active_delegated_capabilities(db, {"id": "dlg", "barn_id": barn}) for barn in ("", None, PRIMARY_BARN_ID)]
        assert [sorted(caps) for caps in run(seed)] == [["health:write", "training:write"]] * 3

    def test_a_delegator_who_moved_home_away_holds_nothing_here(self):
        async def seed(db):
            await db.users.insert_many([person("moved", barn_id=NEW, role="trainer")])
            await db.delegations.insert_one(self.delegation("moved"))
            return await delegation.active_delegated_capabilities(db, self.DELEGATE)
        assert run(seed) == []

    def test_a_delegator_at_home_is_unchanged_and_a_grant_at_another_barn_is_not_read(self):
        async def seed(db):
            await db.users.insert_many([person("home", barn_id=OLD, role="trainer")])
            await db.delegations.insert_many([self.delegation("home"), {**self.delegation("home"), "barn_id": NEW, "capabilities": ["health:write"]}])
            return await delegation.active_delegated_capabilities(db, self.DELEGATE)
        assert run(seed) == ["training:write"]
