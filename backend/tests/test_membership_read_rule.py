"""Who counts at a barn by membership: every site reads a row the way core/active_barn.py does. A corrected row, whose
barn_id differs from a stale account_id, belongs to its barn_id; a person with two rows there acts by the first, not
whichever matches; a mirror row or a role that isn't active doesn't count (AI's #1063 audit, 3 Nov 2026)."""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import barn_members, facility_maintenance as fm
from core.tenancy import PRIMARY_BARN_ID
from test_community_help import BARN, MANAGER, RIDER, _capture_audit, _client, _seeded_db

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
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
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


class TestPrograms:
    """The program member list and admission: the route's own fake database, as test_community_help_programs."""

    @pytest.fixture
    def db(self, monkeypatch):
        monkeypatch.setenv("FACILITY_FEATURES", "help_programs")
        _capture_audit(monkeypatch)
        db = _seeded_db()
        listed = _client(MANAGER, db).get(P).json().get("programs", [])
        current = next(p for p in listed if p["scope"] == "facility")
        assert _client(MANAGER, db).put(f"{P}/rules", json={
            "scope": "facility", "trainer_user_id": None, "version": current["version"], "join_mode": "invitation"}).status_code == 200
        return db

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
        next(u for u in db.users.rows if u["id"] == RIDER["id"])["account_status"] = "suspended"
        assert RIDER["id"] not in self.listed(db)
        assert self.admit(db, MANAGER, RIDER["id"], "revoke").status_code == 200
        assert self.admit(db, MANAGER, RIDER["id"], "invite").status_code == 422        # and not invited back
