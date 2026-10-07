"""Build-Next-3A - account_memberships foundation tests.

BN3A creates the future membership substrate while preserving current
`users.barn_id` / `users.role` runtime behavior. These tests avoid a live
server and pin the additive boundary.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from core.account_memberships import (
    ACCOUNT_TYPE_FACILITY,
    MEMBERSHIP_COLLECTION,
    SOURCE_USERS_MIRROR,
    backfill_account_memberships_from_users,
    compatibility_membership_from_user,
    ensure_account_membership_indexes,
    generated_individual_owner_account_id,
)


ROOT = Path(__file__).resolve().parents[2]


class AsyncRows:
    def __init__(self, rows):
        self._rows = list(rows)

    def __aiter__(self):
        self._iter = iter(self._rows)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class UpdateResult:
    def __init__(self, *, upserted=False, modified=False, matched=False):
        self.upserted_id = "new_id" if upserted else None
        self.modified_count = 1 if modified else 0
        self.matched_count = 1 if matched or modified else 0


class FakeUsers:
    def __init__(self, rows):
        self.rows = rows

    def find(self, *args, **kwargs):
        return AsyncRows(self.rows)


class FakeMemberships:
    def __init__(self):
        self.indexes = []
        self.docs = {}
        self.updates = []

    async def create_index(self, *args, **kwargs):
        self.indexes.append((args, kwargs))

    async def find_one(self, filt, projection=None):
        def hit(doc, query):
            return all(any(hit(doc, c) for c in v) if k == "$or" else doc.get(k) == v for k, v in query.items())
        for doc in self.docs.values():
            if hit(doc, filt):
                return dict(doc)
        return None

    async def update_one(self, filt, update, *, upsert=False):
        key = filt["compatibility_key"]
        self.updates.append((filt, update))

        if "$or" in filt:
            if key not in self.docs:
                return UpdateResult()
            existing = self.docs[key]
            changed = any(
                existing.get(field) != expected["$ne"]
                for condition in filt["$or"]
                for field, expected in condition.items()
            )
            if not changed:
                return UpdateResult()
            self.docs[key] = dict(update["$set"])
            return UpdateResult(modified=True)

        assert upsert is True
        if key in self.docs:
            return UpdateResult(matched=True)

        doc = dict(update["$setOnInsert"])
        self.docs[key] = doc
        return UpdateResult(upserted=True)


class FakeDb:
    def __init__(self, users=None):
        self.users = FakeUsers(users or [])
        self.account_memberships = FakeMemberships()

    def __getitem__(self, name):
        assert name == MEMBERSHIP_COLLECTION
        return self.account_memberships


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_generated_individual_owner_account_id_is_not_raw_user_id():
    user_id = "user_owner_123"
    generated = generated_individual_owner_account_id()
    assert generated.startswith("acct_owner_")
    assert user_id not in generated
    assert generated != user_id


def test_compatibility_membership_projects_current_user_mirror():
    user = {
        "id": "u_1",
        "role": "barn_owner",
        "role_status": "pending_review",
        "barn_id": "barn_a",
        "created_at": "2026-01-01T00:00:00+00:00",
    }

    membership = compatibility_membership_from_user(user, generated_at="2026-06-21T00:00:00+00:00")

    assert membership["source"] == SOURCE_USERS_MIRROR
    assert membership["account_type"] == ACCOUNT_TYPE_FACILITY
    assert membership["account_id"] == "barn_a"
    assert membership["barn_id"] == "barn_a"
    assert membership["user_id"] == "u_1"
    assert membership["role"] == "barn_owner"
    assert membership["role_status"] == "pending_review"
    assert membership["membership_status"] == "pending_review"
    assert membership["relationship_type"] == "manager"
    assert membership["is_primary"] is True
    assert membership["mirror_user_barn_id"] == "barn_a"
    assert membership["mirror_user_role"] == "barn_owner"


def test_compatibility_membership_is_stable_and_legacy_safe():
    user = {"id": "u_legacy", "role": "horse_owner"}
    first = compatibility_membership_from_user(user, generated_at="t1")
    second = compatibility_membership_from_user(user, generated_at="t2")

    assert first["id"] == second["id"]
    assert first["compatibility_key"] == second["compatibility_key"]
    assert first["barn_id"] == "primary"
    assert first["relationship_type"] == "owner"


def test_suspended_user_projects_suspended_membership_status():
    membership = compatibility_membership_from_user(
        {
            "id": "u_suspended",
            "role": "trainer",
            "barn_id": "barn_a",
            "account_status": "suspended",
        }
    )
    assert membership["membership_status"] == "suspended"
    assert membership["relationship_type"] == "trainer"


def test_rejected_user_projects_rejected_membership_status():
    membership = compatibility_membership_from_user(
        {
            "id": "u_rejected",
            "role": "service_provider",
            "barn_id": "barn_a",
            "role_status": "rejected",
        }
    )
    assert membership["membership_status"] == "rejected"
    assert membership["relationship_type"] == "vendor"


def test_account_membership_indexes_are_named_and_future_safe():
    db = FakeDb()
    asyncio.run(ensure_account_membership_indexes(db))
    names = {kwargs["name"] for _args, kwargs in db.account_memberships.indexes}
    assert names == {
        "am_id_unique",
        "am_user_status",
        "am_account_status",
        "am_barn_role_status",
        "am_compatibility_key_unique",
    }
    compatibility = [kwargs for _args, kwargs in db.account_memberships.indexes
                     if kwargs["name"] == "am_compatibility_key_unique"][0]
    assert compatibility["unique"] is True
    assert compatibility["sparse"] is True


def test_backfill_upserts_one_users_mirror_membership_per_user():
    db = FakeDb([
        {"id": "u_1", "role": "admin", "barn_id": "barn_a", "created_at": "created"},
        {"id": "u_2", "role": "horse_owner", "barn_id": "barn_b"},
        {"email": "missing-id@example.com", "role": "trainer"},
    ])

    first = asyncio.run(backfill_account_memberships_from_users(db, generated_at="now"))
    second = asyncio.run(backfill_account_memberships_from_users(db, generated_at="now"))

    assert first == {"scanned": 2, "upserted": 2, "modified": 0, "skipped": 1, "adopted": 0, "twins": 0}
    assert second == {"scanned": 2, "upserted": 0, "modified": 0, "skipped": 1, "adopted": 0, "twins": 0}
    assert len(db.account_memberships.docs) == 2
    assert {doc["account_id"] for doc in db.account_memberships.docs.values()} == {"barn_a", "barn_b"}
    assert all(doc["source"] == SOURCE_USERS_MIRROR for doc in db.account_memberships.docs.values())


def test_backfill_only_updates_existing_membership_when_mirror_fields_change():
    db = FakeDb()
    asyncio.run(backfill_account_memberships_from_users(
        db,
        users=[{"id": "u_change", "role": "horse_owner", "barn_id": "barn_a"}],
        generated_at="t1",
    ))
    original = dict(next(iter(db.account_memberships.docs.values())))

    unchanged = asyncio.run(backfill_account_memberships_from_users(
        db,
        users=[{"id": "u_change", "role": "horse_owner", "barn_id": "barn_a"}],
        generated_at="t2",
    ))
    assert unchanged == {"scanned": 1, "upserted": 0, "modified": 0, "skipped": 0, "adopted": 0, "twins": 0}
    assert next(iter(db.account_memberships.docs.values())) == original

    changed = asyncio.run(backfill_account_memberships_from_users(
        db,
        users=[{"id": "u_change", "role": "trainer", "barn_id": "barn_a"}],
        generated_at="t3",
    ))
    assert changed == {"scanned": 1, "upserted": 0, "modified": 1, "skipped": 0, "adopted": 0, "twins": 0}
    updated = next(iter(db.account_memberships.docs.values()))
    assert updated["role"] == "trainer"
    assert updated["updated_at"] == "t3"


def test_backfill_accepts_explicit_plain_iterable_for_migration_tests():
    db = FakeDb()
    result = asyncio.run(backfill_account_memberships_from_users(
        db,
        users=[{"id": "u_plain", "role": "trainer", "barn_id": "barn_plain"}],
        generated_at="now",
    ))

    assert result == {"scanned": 1, "upserted": 1, "modified": 0, "skipped": 0, "adopted": 0, "twins": 0}
    only = next(iter(db.account_memberships.docs.values()))
    assert only["user_id"] == "u_plain"
    assert only["account_id"] == "barn_plain"


def test_bn3a_is_wired_without_replacing_current_auth_or_tenancy():
    lifespan_src = _read("backend/core/lifespan.py")
    auth_src = _read("backend/core/auth.py")
    tenancy_src = _read("backend/core/tenancy.py")

    assert "ensure_account_membership_indexes" in lifespan_src
    assert "backfill_account_memberships_from_users" in lifespan_src
    assert "cannot skip locked startup work" in lifespan_src
    assert "continue to drive auth and route scoping" in lifespan_src
    assert "db.users.find_one" in auth_src
    assert "user[\"barn_id\"] = resolve_barn_id(user)" in auth_src
    assert "return user.get(\"barn_id\") or PRIMARY_BARN_ID" in tenancy_src
    assert MEMBERSHIP_COLLECTION not in auth_src
    assert MEMBERSHIP_COLLECTION not in tenancy_src


def test_a_private_workspace_is_a_personal_account_and_the_mirror_yields_primary_to_an_invite_row():
    """F-30-4: a signup that has not created or joined a barn (FD-2026-10-02-44)
    is not a facility member; and one person holds one primary membership per
    account, which an accepted invite's own row keeps."""
    private = compatibility_membership_from_user(
        {"id": "u-1", "role": "horse_owner", "barn_id": "acct_owner_abc", "workspace": "private"}, generated_at="2026-10-04T00:00:00+00:00")
    assert (private["account_type"], private["account_id"], private["barn_id"]) == ("individual_owner", "acct_owner_abc", None)
    in_barn = compatibility_membership_from_user(
        {"id": "u-2", "role": "trainer", "barn_id": "barn-1", "workspace": "barn"}, generated_at="2026-10-04T00:00:00+00:00")
    assert (in_barn["account_type"], in_barn["barn_id"]) == ("facility", "barn-1")

    db = FakeDb()
    db.account_memberships.docs["invite:barn-1:u-2:trainer"] = {
        "compatibility_key": "invite:barn-1:u-2:trainer", "user_id": "u-2", "source": "invite", "account_id": "barn-1", "is_primary": True}
    asyncio.run(backfill_account_memberships_from_users(
        db, users=[{"id": "u-2", "role": "trainer", "barn_id": "barn-1"}, {"id": "u-3", "role": "groom", "barn_id": "barn-1"}]))
    assert db.account_memberships.docs["users_mirror:u-2"]["is_primary"] is False
    assert db.account_memberships.docs["users_mirror:u-3"]["is_primary"] is True
    assert db.account_memberships.docs["invite:barn-1:u-2:trainer"]["is_primary"] is True


def test_the_mirror_yields_to_an_invite_row_whose_account_id_is_stale_f30_10():
    """Production's one case: the invite row repaired under F-25-2 has the
    right `barn_id` and `account_id` still `primary`. The mirror must still
    find it. A primary invite row in a different barn does not count."""
    db = FakeDb()
    db.account_memberships.docs["invite:primary:u-2:trainer"] = {
        "compatibility_key": "invite:primary:u-2:trainer", "user_id": "u-2", "source": "invite",
        "account_id": "primary", "barn_id": "barn-1", "is_primary": True}
    db.account_memberships.docs["invite:barn-9:u-4:trainer"] = {
        "compatibility_key": "invite:barn-9:u-4:trainer", "user_id": "u-4", "source": "invite",
        "account_id": "barn-9", "barn_id": "barn-9", "is_primary": True}
    asyncio.run(backfill_account_memberships_from_users(
        db, users=[{"id": "u-2", "role": "trainer", "barn_id": "barn-1"}, {"id": "u-4", "role": "trainer", "barn_id": "barn-1"}]))
    assert db.account_memberships.docs["users_mirror:u-2"]["is_primary"] is False
    assert db.account_memberships.docs["users_mirror:u-4"]["is_primary"] is True



def test_an_invite_row_with_a_stale_key_is_refreshed_in_place_not_duplicated_f30_11():
    """Production's invite row for the trainer was repaired by hand (F-25-2,
    then 32.8) and still carries `compatibility_key` `invite:primary:...`. A
    later accept of an invite into the same barn must find that row by what it
    is and correct its key, keeping its id, rather than insert a twin."""
    from core.account_memberships import upsert_invite_membership
    from tests.test_owner_sees_everything import _RichDB

    db = _RichDB()
    db.account_memberships.rows.append({
        "id": "am_old", "compatibility_key": "invite:primary:u-2:trainer", "source": "invite",
        "user_id": "u-2", "account_id": "barn-1", "barn_id": "barn-1", "role": "trainer",
        "is_primary": True, "created_at": "2026-09-25T00:00:00Z"})
    user = {"id": "u-2", "role": "trainer", "barn_id": "barn-1"}

    doc = asyncio.run(upsert_invite_membership(
        db, user, invite={"id": "inv-2", "role": "trainer"}, barn_id="barn-1", is_primary=True))

    rows = [r for r in db.account_memberships.rows if r["source"] == "invite"]
    assert len(rows) == 1
    assert rows[0]["compatibility_key"] == "invite:barn-1:u-2:trainer" == doc["compatibility_key"]
    assert rows[0]["id"] == "am_old"
    assert rows[0]["created_at"] == "2026-09-25T00:00:00Z"
    assert rows[0]["account_id"] == "barn-1" and rows[0]["is_primary"] is True

    # A first acceptance still creates the row, with its id and created_at.
    doc = asyncio.run(upsert_invite_membership(
        db, {"id": "u-3", "role": "groom"}, invite={"id": "inv-3", "role": "groom"}, barn_id="barn-1"))
    new = [r for r in db.account_memberships.rows if r["user_id"] == "u-3"]
    assert len(new) == 1 and new[0]["id"] == doc["id"] and new[0]["created_at"] and new[0]["is_primary"] is False


class _ListColl:
    """A tiny list-backed collection for the F-35-5 tests: the shared fakes
    are keyed on `compatibility_key`, which is the field these rows lack."""

    def __init__(self):
        self.rows = []

    async def create_index(self, *args, **kwargs):
        return None

    @staticmethod
    def _hit(row, query):
        for k, v in query.items():
            if k == "$or":
                if not any(_ListColl._hit(row, c) for c in v):
                    return False
            elif isinstance(v, dict) and "$exists" in v:
                if (k in row) != bool(v["$exists"]):
                    return False
            elif isinstance(v, dict) and "$ne" in v:
                if row.get(k) == v["$ne"]:
                    return False
            elif row.get(k) != v:
                return False
        return True

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if self._hit(row, query):
                return dict(row)
        return None

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if self._hit(row, query):
                row.update(update.get("$set") or {})
                return UpdateResult(modified=True)
        if upsert:
            doc = {**(update.get("$setOnInsert") or {}), **(update.get("$set") or {})}
            self.rows.append(doc)
            return UpdateResult(upserted=True)
        return UpdateResult()


class _ListDb:
    def __init__(self, users):
        self.users = FakeUsers(users)
        self.account_memberships = _ListColl()

    def __getitem__(self, name):
        return getattr(self, name)


def test_the_rebuild_adopts_a_seed_eras_keyless_mirror_row_instead_of_inserting_beside_it_f35_5():
    """Production's UAT-R8: the seed wrote a `users_mirror` row with its own id
    and no compatibility key; the next startup inserted the keyed row beside
    it, two primary mirror rows for one account."""
    user = {"id": "u-8", "role": "horse_owner", "barn_id": "acct_owner_abc", "workspace": "private"}
    db = _ListDb([user])
    db.account_memberships.rows.append({
        "id": "am_seed", "source": "users_mirror", "user_id": "u-8", "account_id": "acct_owner_abc",
        "account_type": "individual_owner", "barn_id": None, "is_primary": True, "created_by_seed": "build_next_12a"})

    result = asyncio.run(backfill_account_memberships_from_users(db))

    rows = db.account_memberships.rows
    assert len(rows) == 1 and rows[0]["id"] == "am_seed"
    assert rows[0]["compatibility_key"] == "users_mirror:u-8"
    assert rows[0]["account_id"] == "acct_owner_abc" and rows[0]["barn_id"] is None
    assert result["adopted"] == 1 and result["upserted"] == 0 and result["twins"] == 0

    # The next boot finds the adopted row by its key and writes nothing.
    again = asyncio.run(backfill_account_memberships_from_users(db))
    assert len(rows) == 1 and again["adopted"] == 0 and again["modified"] == 0


def test_an_existing_twin_is_counted_and_left_for_the_operator_f35_5():
    user = {"id": "u-8", "role": "horse_owner", "barn_id": "acct_owner_abc", "workspace": "private"}
    db = _ListDb([user])
    db.account_memberships.rows.append({
        "id": "am_seed", "source": "users_mirror", "user_id": "u-8", "account_id": "acct_owner_abc",
        "account_type": "individual_owner", "barn_id": None, "is_primary": True})
    asyncio.run(backfill_account_memberships_from_users(db))  # adopts
    db.account_memberships.rows.append({
        "id": "am_seed_2", "source": "users_mirror", "user_id": "u-8", "account_id": "acct_owner_abc",
        "account_type": "individual_owner", "barn_id": None, "is_primary": True})

    result = asyncio.run(backfill_account_memberships_from_users(db))

    assert result["twins"] == 1 and result["adopted"] == 0
    assert len(db.account_memberships.rows) == 2  # nothing deleted at startup
