"""The fence (core/student_reach.withheld_from): every profile, login and rider row of the students one person is
withheld from, worked out from the signed-in person's id where a staff branch reads. Each profile and login in it is
one out_of_reach says yes to, so the two never disagree; a read that fails refuses every caller alike; nothing about it
goes on the user dict. The routes that read it are tested in test_student_reach_fence_*.py.

Real Mongo, except the source scans."""
import asyncio
import uuid

import pytest
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import safeguarding, student_reach
from core.mongo import mongo_client_kwargs

BARN = "barn-f"
UNREAD = "These words are the route's own."


async def seed(db):
    """sp-teen and sp-teen-2 are one student (both name the login teen); r-teen is sp-teen's rider row and r-teen-login
    a row that names only the login. sp-other (login kid2, row r-other) is another student. mgr, mgr2, own and trn are
    staff of the barn."""
    await db.users.insert_many([
        {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Manager One"},
        {"id": "mgr2", "role": "barn_manager", "barn_id": BARN, "full_name": "Manager Two"},
        {"id": "own", "role": "barn_owner", "barn_id": BARN, "full_name": "Barn Owner"},
        {"id": "trn", "role": "trainer", "barn_id": BARN, "full_name": "Trainer One"},
        {"id": "teen", "role": "rider", "barn_id": BARN, "full_name": "Teen Rider", "minor_status": "minor_13_to_17"},
        {"id": "kid2", "role": "rider", "barn_id": BARN, "full_name": "Other Rider", "minor_status": "minor_13_to_17"},
    ])
    await db.student_profiles.insert_many([
        {"id": "sp-teen", "barn_id": BARN, "user_id": "teen", "full_name": "Teen Rider", "minor_status": "minor_13_to_17"},
        {"id": "sp-teen-2", "barn_id": BARN, "user_id": "teen", "full_name": "Teen Rider", "minor_status": "minor_13_to_17"},
        {"id": "sp-other", "barn_id": BARN, "user_id": "kid2", "full_name": "Other Rider", "minor_status": "minor_13_to_17"},
    ])
    await db.riders.insert_many([
        {"id": "r-teen", "barn_id": BARN, "name": "Teen Rider", "student_profile_id": "sp-teen", "user_id": "teen",
         "minor_status": "minor_13_to_17"},
        {"id": "r-teen-login", "barn_id": BARN, "name": "Teen Rider", "user_id": "teen", "minor_status": "minor_13_to_17"},
        {"id": "r-other", "barn_id": BARN, "name": "Other Rider", "student_profile_id": "sp-other", "user_id": "kid2",
         "minor_status": "minor_13_to_17"},
    ])


async def withhold(db, person, *, profile="sp-teen", **row):
    """A row that withholds this person from the student."""
    await db[safeguarding.REPORTS_COLLECTION].insert_one({
        "id": f"sg-{person}-{profile}", "barn_id": BARN, "student_profile_id": profile, "about_user_id": person,
        "guardian_notice_exception": True, "status": "open", **row})


@pytest.fixture
def world(mongo_url, _require_mongo):
    """Runs ``scenario(db)`` on a new database holding ``seed``, dropped afterwards."""
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_student_fence_test_" + uuid.uuid4().hex]
            try:
                await seed(db)
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def fence_of(db, person):
    return student_reach.withheld_from(db, user_id=person, unread=UNREAD)


# ------------------------------------------------------------------ the fence and out_of_reach agree

def test_the_fence_holds_every_profile_login_and_rider_row_of_the_student(world):
    async def scenario(db):
        await withhold(db, "mgr2")
        fence = await fence_of(db, "mgr2")
        assert fence.profile_ids == {"sp-teen", "sp-teen-2"}
        # r-teen too: a rider row's own id is read as a login, as older rows reuse the login id
        # (core/minor_communication._RIDER_USER_FIELDS), and out_of_reach answers the same for it.
        assert fence.account_ids == {"teen", "r-teen"}
        assert fence.rider_ids == {"r-teen", "r-teen-login"}
    world(scenario)


@pytest.mark.parametrize("person", ["mgr2", "own", "trn"])
def test_the_fence_and_out_of_reach_agree_on_every_profile_and_login(world, person):
    async def scenario(db):
        await withhold(db, person, profile="sp-teen-2")   # named on the second profile only
        fence = await fence_of(db, person)
        for profile in ("sp-teen", "sp-teen-2", "sp-other"):
            assert (profile in fence.profile_ids) is await student_reach.out_of_reach(db, person, profile_id=profile), profile
        for login in ("teen", "r-teen", "kid2", "r-other"):
            assert (login in fence.account_ids) is await student_reach.out_of_reach(db, person, account_id=login), login
        assert fence.profile_ids == {"sp-teen", "sp-teen-2"} and fence.account_ids == {"teen", "r-teen"}
    world(scenario)


def test_a_rider_row_naming_the_login_is_fenced_and_one_naming_another_login_is_not(world):
    async def scenario(db):
        await withhold(db, "mgr2")
        fence = await fence_of(db, "mgr2")
        rows = {row["id"]: row async for row in db.riders.find({}, {"_id": 0})}
        assert {rid for rid, row in rows.items() if fence.holds_rider(row)} == {"r-teen", "r-teen-login"}
        assert fence.holds_rider({"id": "new-row", "user_id": "teen"})
        assert not fence.holds_rider({"id": "new-row", "user_id": "kid2", "student_profile_id": "sp-other"})
    world(scenario)


def test_someone_withheld_from_no_one_has_an_empty_fence(world):
    async def scenario(db):
        await withhold(db, "mgr2")
        for person in ("mgr", "own", "trn"):
            fence = await fence_of(db, person)
            assert not fence and fence == student_reach.Fence(), person
    world(scenario)


@pytest.mark.parametrize("row", [{"status": "closed"}, {"guardian_notice_exception": False},
                                 {"student_profile_id": None}], ids=["closed", "no-notice-exception", "no-profile"])
def test_a_row_that_withholds_no_one_fences_nothing(world, row):
    async def scenario(db):
        await withhold(db, "mgr2", **row)
        assert not await fence_of(db, "mgr2")
        assert await student_reach.out_of_reach(db, "mgr2", profile_id="sp-teen") is False
    world(scenario)


def test_a_withheld_owner_is_fenced_too(world):
    async def scenario(db):
        await withhold(db, "own")
        assert (await fence_of(db, "own")).profile_ids == {"sp-teen", "sp-teen-2"}
    world(scenario)


def test_the_fence_covers_only_that_student(world):
    async def scenario(db):
        await withhold(db, "mgr2")
        fence = await fence_of(db, "mgr2")
        assert not fence.names(profile_id="sp-other", account_ids=["kid2"], rider_id="r-other")
    world(scenario)


# ------------------------------------------------------------------ failing closed

def test_a_call_that_names_no_person_raises():
    for person in (None, ""):
        with pytest.raises(ValueError):
            asyncio.run(student_reach.withheld_from(None, user_id=person, unread=UNREAD))


@pytest.mark.parametrize("person", ["mgr", "mgr2"])
def test_when_the_fence_cant_be_read_every_caller_is_refused_alike_in_the_routes_words(world, monkeypatch, person):
    async def scenario(db):
        await withhold(db, "mgr2")

        async def unreadable(*args, **kwargs):
            raise PyMongoError("no answer")
        monkeypatch.setattr(student_reach, "_fence", unreadable)
        with pytest.raises(HTTPException) as refused:
            await fence_of(db, person)
        assert (refused.value.status_code, refused.value.detail) == (503, UNREAD)
    world(scenario)


def test_a_failed_confirmation_is_never_an_empty_fence(world, monkeypatch):
    async def scenario(db):
        await withhold(db, "mgr2")

        async def unreadable(*args, **kwargs):
            raise PyMongoError("no answer")
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unreadable)
        with pytest.raises(HTTPException) as refused:
            await fence_of(db, "mgr2")
        assert (refused.value.status_code, refused.value.detail) == (503, UNREAD)
    world(scenario)


# ------------------------------------------------------------------ the clauses

FENCE = student_reach.Fence(frozenset({"sp-teen"}), frozenset({"teen"}), frozenset({"r-teen"}))


def test_an_empty_fence_adds_nothing_to_a_query():
    query = {"barn_id": BARN}
    for clause in (student_reach.riders_clause(student_reach.Fence()), student_reach.profiles_clause(student_reach.Fence()),
                   student_reach.subject_clause(student_reach.Fence(), account_fields=("user_id",))):
        assert clause == {}
        assert student_reach.fenced(query, clause) == {"barn_id": BARN}


def test_a_clause_sits_beside_the_querys_own_and_without_changing_it():
    query = {"barn_id": BARN, "$and": [{"status": "active"}], "$or": [{"a": 1}, {"b": 2}]}
    narrowed = student_reach.fenced(query, student_reach.riders_clause(FENCE))
    assert narrowed == {"barn_id": BARN, "$or": [{"a": 1}, {"b": 2}],
                        "$and": [{"status": "active"}, {"id": {"$nin": ["r-teen"]}}]}
    assert query == {"barn_id": BARN, "$and": [{"status": "active"}], "$or": [{"a": 1}, {"b": 2}]}


def test_the_subject_clause_leaves_out_each_named_field():
    clause = student_reach.subject_clause(FENCE, rider_field="rider_id", profile_field="student_profile_id",
                                          account_fields=("subject_user_id",))
    assert clause == {"$and": [{"rider_id": {"$nin": ["r-teen"]}}, {"student_profile_id": {"$nin": ["sp-teen"]}},
                               {"subject_user_id": {"$nin": ["teen"]}}]}
    assert student_reach.subject_clause(FENCE, rider_field=None, profile_field=None) == {}


def test_a_clause_leaves_out_the_fenced_rows_in_mongo(world):
    async def scenario(db):
        await withhold(db, "mgr2")
        fence = await fence_of(db, "mgr2")
        riders = await db.riders.find(student_reach.fenced({"barn_id": BARN}, student_reach.riders_clause(fence)),
                                      {"_id": 0, "id": 1}).to_list(None)
        profiles = await db.student_profiles.find(student_reach.fenced({"barn_id": BARN},
                                                                       student_reach.profiles_clause(fence)),
                                                  {"_id": 0, "id": 1}).to_list(None)
        assert [r["id"] for r in riders] == ["r-other"]
        assert [p["id"] for p in profiles] == ["sp-other"]
    world(scenario)


# ------------------------------------------------------------------ never on the user

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def _plain(target):
    """A name, or names unpacked: never a key or attribute of something else."""
    import ast
    if isinstance(target, (ast.Tuple, ast.List)):
        return all(_plain(t) for t in target.elts)
    return isinstance(target.value if isinstance(target, ast.Starred) else target, ast.Name)


def _fence_calls(node):
    import ast
    return [n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "student_reach"]


def test_the_module_never_writes_into_the_user_or_the_request():
    import ast
    tree = ast.parse((ROOT / "core" / "student_reach.py").read_text())
    for node in ast.walk(tree):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
            node, (ast.AugAssign, ast.AnnAssign)) else []
        assert all(_plain(t) for t in targets), ast.unparse(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            assert not (node.func.value.id in ("user", "request") and node.func.attr in ("update", "setdefault")), \
                ast.unparse(node)
        assert not (isinstance(node, ast.Attribute) and node.attr == "state"), ast.unparse(node)


def test_no_caller_keeps_the_fence_on_the_user_or_the_request():
    import ast
    for path in sorted([*(ROOT / "core").rglob("*.py"), *(ROOT / "routes").rglob("*.py")]):
        source = path.read_text()
        if "student_reach" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None \
                    and _fence_calls(node.value):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                assert all(_plain(t) for t in targets), f"{path.name}: {ast.unparse(node)}"


def test_the_signed_in_user_looks_the_same_whether_or_not_they_are_withheld(client, isolated_app_database):
    from core.auth import create_token
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Hill Barn", "status": "active"})   # a name without the words checked below
    db.users.insert_one({"id": "mgr2", "email": "mgr2@example.test", "full_name": "Manager Two", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.student_profiles.insert_one({"id": "sp-teen", "barn_id": BARN, "user_id": "teen", "minor_status": "minor_13_to_17"})
    headers = {"Authorization": f"Bearer {create_token('mgr2', 'barn_manager', BARN)}"}
    before = client.get("/api/auth/me", headers=headers)
    db[safeguarding.REPORTS_COLLECTION].insert_one({
        "id": "sg-mgr2", "barn_id": BARN, "student_profile_id": "sp-teen", "about_user_id": "mgr2",
        "guardian_notice_exception": True, "status": "open"})
    after = client.get("/api/auth/me", headers=headers)
    assert (before.status_code, after.status_code) == (200, 200), after.text
    assert set(after.json()) == set(before.json())
    assert "sp-teen" not in after.text and "withheld" not in after.text.lower() and "fence" not in after.text.lower()
