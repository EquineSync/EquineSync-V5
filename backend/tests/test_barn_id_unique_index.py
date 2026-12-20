"""barns.id is unique (approved on #1670, 7807512970; the lead's four points on #2101, 7807824714).

Without the index, a checkout and a comp grant could each find no workspace and create the same person's one in the
same instant, leaving two rows with one id; readers and webhook updates then picked either. With it, the second
insert fails: checkout reads the row that won and carries on (here); a comp grant's transaction conflicts and is
tried again, or is refused (tests/test_comp_transactions.py). Rows that already share an id fail the index build at
startup, reported as the "barn_ids" block, which /api/health/ready lists (so it answers 503), and stop nothing else.
The read-only inventory lists them, to be run before that release.

Tests that build their own database make the index themselves, as startup does on the app's.
"""
import asyncio
import importlib.util
import uuid
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

from core.mongo import mongo_client_kwargs

BACKEND = Path(__file__).resolve().parents[1]


def _on_db(mongo_url, scenario):
    async def run():
        client = AsyncIOMotorClient(mongo_url, **mongo_client_kwargs(mongo_url))
        db = client[f"bidx_{uuid.uuid4().hex[:12]}"]
        try:
            await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


@pytest.fixture
def blocks():
    """The startup blocks as this test leaves them, put back afterwards."""
    from core import runtime_state
    saved = dict(runtime_state._index_blocks)
    yield runtime_state
    runtime_state._index_blocks.clear()
    runtime_state._index_blocks.update(saved)


def test_barn_ids_are_unique_under_one_named_index(mongo_url, _require_mongo):
    from core import tenancy

    async def scenario(db):
        await tenancy.ensure_barn_id_index(db)
        indexes = await db.barns.index_information()
        assert tenancy.BARN_ID_INDEX in indexes, sorted(indexes)
        index = indexes[tenancy.BARN_ID_INDEX]
        assert index["key"] == [("id", 1)] and index.get("unique") is True, index
        await db.barns.insert_one({"id": "barn-once"})
        with pytest.raises(DuplicateKeyError):
            await db.barns.insert_one({"id": "barn-once"})
        # An upsert on {"id": ...} (core/tenancy.write_barn_profile, core/barn_unification) is still one row when
        # many write at once: MongoDB tries the losing upsert again as an update.
        await asyncio.gather(*(tenancy.write_barn_profile(db, "barn-many", {"name": f"Barn {n}"}) for n in range(20)))
        assert await db.barns.count_documents({"id": "barn-many"}) == 1
    _on_db(mongo_url, scenario)


def test_it_is_the_one_index_the_saves_that_already_make_one_ask_for(mongo_url, _require_mongo, blocks):
    """The independent review of this PR: three saves already make a unique index on barns.id under MongoDB's default
    name, ``id_1`` (the barn clock's, core/notification_editor_commands.py; ``cas_fields``, core/onboarding_commands.py;
    a care editor's, core/care_editor_commands.py). MongoDB refuses the same index under another name, so startup
    would have failed its block (503, though no rows share an id) where one exists, and each such save would have
    answered 500 where startup made it first. It is the same index, by the same name, in either order."""
    from core import lifespan, onboarding_commands, tenancy

    async def a_barn_clock_save_makes_it(db):
        # As core/notification_editor_commands.py does on each barn clock save.
        await db["barns"].create_index([("id", 1)], unique=True)

    async def scenario(db):
        assert tenancy.BARN_ID_INDEX == "id_1"
        await a_barn_clock_save_makes_it(db)                        # a save first, as in production
        await lifespan.ensure_barn_ids(db)
        assert blocks._index_blocks["barn_ids"] is True
        await a_barn_clock_save_makes_it(db)                        # and after startup
        await onboarding_commands.cas_fields(db.barns, {"id": "barn-cas"}, None, {"name": "Cas Barn"})
        unique_on_id = [name for name, index in (await db.barns.index_information()).items()
                        if index["key"] == [("id", 1)]]
        assert unique_on_id == ["id_1"], unique_on_id
    _on_db(mongo_url, scenario)


def test_rows_already_sharing_an_id_fail_their_own_block_and_nothing_else(mongo_url, _require_mongo, blocks):
    from core import lifespan, tenancy

    async def scenario(db):
        await db.barns.insert_many([{"id": "barn-twice", "name": "First"}, {"id": "barn-twice", "name": "Second"}])
        try:
            await lifespan.ensure_barn_ids(db)
        except DuplicateKeyError:
            pytest.fail("startup stopped on rows that share an id")
        assert "barn_ids" in blocks.failed_index_blocks()
        # /api/health/ready lists the failed block (runtime_state.snapshot), and so answers 503.
        assert "barn_ids" in blocks.snapshot()["index_blocks_failed"]
        assert tenancy.BARN_ID_INDEX not in await db.barns.index_information()
        await db.barns.delete_one({"name": "Second"})
        await lifespan.ensure_barn_ids(db)
        assert blocks._index_blocks["barn_ids"] is True
        assert tenancy.BARN_ID_INDEX in await db.barns.index_information()
    _on_db(mongo_url, scenario)


def test_startup_builds_it_as_a_block_of_its_own():
    # Outside the other blocks, whose failure would skip it (as notifications.id's:
    # tests/test_notification_id_unique_index.py).
    source = (BACKEND / "core" / "lifespan.py").read_text()
    assert "await ensure_barn_ids(db)" in source, "startup never builds the barns.id index"
    after_task_engine = source.index('runtime_state.mark_index_block("task_engine", False)')
    call = source.index("await ensure_barn_ids(db)")
    assert call > after_task_engine
    assert source[after_task_engine:call].count("\n        try:") == 0


class _AnotherCheckoutFirst:
    """The database a checkout writes through, where another checkout creates the same workspace just before this
    one's insert (after its read found none)."""

    def __init__(self, db, row):
        self._db, self._row = db, row

    def __getattr__(self, name):
        real = getattr(self._db, name)
        if name != "barns":
            return real
        row = self._row

        class _Barns:
            def __getattr__(self, attribute):
                return getattr(real, attribute)

            async def insert_one(self, document, *args, **kwargs):
                await real.insert_one(dict(row))
                return await real.insert_one(document, *args, **kwargs)
        return _Barns()


def test_a_checkout_that_loses_the_race_for_a_new_workspace_carries_on_with_the_one_that_won(mongo_url,
                                                                                             _require_mongo):
    """The lead's first point: the second insert raises a duplicate-key error, and checkout reads the row and carries
    on, rather than a 500 (and, before the index, rather than a second row with the same id)."""
    from core.billing_workspace import personal_workspace_id
    from core import tenancy
    from routes import subscriptions
    person = {"id": "owner-race", "email": "owner-race@example.test", "full_name": "Rae Racer", "role": "horse_owner",
              "barn_id": "facility", "email_verified": True}

    async def scenario(db):
        await tenancy.ensure_barn_id_index(db)
        workspace = personal_workspace_id(person)
        winner = {"id": workspace, "name": "Rae Racer Membership", "created_by": "the other checkout"}
        barn = await subscriptions._resolve_or_create_barn(_AnotherCheckoutFirst(db, winner), person,
                                                           tier="individual_owner")
        assert barn["id"] == workspace and barn["created_by"] == "the other checkout", barn
        assert await db.barns.count_documents({"id": workspace}) == 1
    _on_db(mongo_url, scenario)


def _inventory():
    spec = importlib.util.spec_from_file_location("barn_id_duplicate_inventory",
                                                  BACKEND / "scripts" / "barn_id_duplicate_inventory.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_read_only_inventory_lists_ids_rows_share_and_writes_nothing(mongo_url, _require_mongo):
    """The lead's third point: the report to run before the release, against the database it would deploy on."""
    inventory = _inventory()

    async def scenario(db):
        await db.barns.insert_many([
            {"id": "barn-shared", "subscription_id": "sub_a", "subscription_tier_code": "starter_barn",
             "created_at": "2026-01-01T00:00:00+00:00", "created_by": "u1", "name": "Shared Barn"},
            {"id": "barn-shared", "subscription_id": None, "created_at": "2026-02-01T00:00:00+00:00",
             "created_by": "u1", "name": "Shared Barn"},
            {"id": "barn-alone", "created_at": "2026-01-01T00:00:00+00:00"},
        ])
        await db.subscriptions.insert_many([{"id": "sub_a", "barn_id": "barn-shared", "status": "active"}])
        before = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
        report = await inventory.inventory(db)
        assert report["duplicate_ids"] == 1 and report["rows_sharing_an_id"] == 2, report
        assert report["id_indexes"] == [] and report["startup_builds"] is True, report   # once the rows are repaired
        assert report["collection_collation"] is None, report
        [shared] = report["barns"]
        assert shared["id"] == "barn-shared" and len(shared["rows"]) == 2
        assert [r["subscription_id"] for r in shared["rows"]] == ["sub_a", None]
        assert shared["subscriptions_naming_it"] == 1
        assert "name" not in shared["rows"][0], "the inventory lists ids and fields, not names"
        after = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
        assert after == before, "the inventory wrote something"

        await db.barns.delete_many({"id": "barn-shared", "subscription_id": None})
        assert (await inventory.inventory(db))["duplicate_ids"] == 0
        # The indexes already on barns.id, and whether startup's build passes over them: the inventory's answer must be
        # MongoDB's own, so each case asks the inventory, then runs startup's build and checks MongoDB's answer (builds,
        # or the error code it refuses with) and that the inventory said the same. A wrong "builds" is the answer the
        # release rehearsal can never take: it would deploy into a readiness 503. The cases are those the inventory has
        # answered wrongly or could: an id_1 on another key, an empty partial filter (a filter all the same), startup's
        # index under another name with an option that does not identify an index (a TTL, hidden, the simple
        # collation, which MongoDB stores as none), and indexes MongoDB keeps beside startup's.
        from pymongo.errors import OperationFailure
        from core import tenancy
        builds, unique, en = "builds", {"unique": True}, {"locale": "en", "strength": 2}

        async def asked_and_built(cases):
            answers = {}
            for case, (indexes, expected) in cases.items():
                await db.barns.drop_indexes()
                for keys, options in indexes:
                    await db.barns.create_index(keys, **options)
                report = await inventory.inventory(db)
                named = {i["name"] for i in report["id_indexes"]}
                assert named == {options.get("name", "id_1") for _, options in indexes}, (case, report["id_indexes"])
                try:
                    await tenancy.ensure_barn_id_index(db)
                    built = builds
                except OperationFailure as refused:
                    built = refused.code
                answers[case] = {"said": report["startup_builds"], "built": built, "expected": expected}
            await db.barns.drop_indexes()
            wrong = {case: answer for case, answer in answers.items()
                     if answer["built"] != answer["expected"] or answer["said"] != (answer["built"] == builds)}
            assert not wrong, wrong
            return report

        on_id = [("id", 1)]
        await asked_and_built({
            "none": ([], builds),
            "the plain unique id_1 a save makes": ([(on_id, unique)], builds),
            "a hidden plain unique id_1": ([(on_id, {**unique, "hidden": True})], builds),
            "a plain unique id_1 with the simple collation": ([(on_id, {**unique, "collation": {"locale": "simple"}})],
                                                              builds),
            "the same index under another name": ([(on_id, {**unique, "name": "barns_id_unique"})], 85),
            "the same index under another name, hidden": ([(on_id, {**unique, "hidden": True, "name": "id_h"})], 85),
            "the same index under another name, with the simple collation": ([(on_id, {
                **unique, "collation": {"locale": "simple"}, "name": "id_simple"})], 85),
            "a unique TTL index on id under another name": ([(on_id, {
                **unique, "expireAfterSeconds": 3600, "name": "legacy_ttl"})], 85),
            "a sparse unique id_1": ([(on_id, {**unique, "sparse": True})], 86),
            "a non-unique id_1": ([(on_id, {})], 86),
            "id_1 with a TTL": ([(on_id, {**unique, "expireAfterSeconds": 3600})], 85),
            "id_1 with an empty partial filter": ([(on_id, {**unique, "partialFilterExpression": {}})], 86),
            "a collated unique id_1": ([(on_id, {**unique, "collation": en})], 86),
            "id_1 on another key": ([([("other", 1)], {"name": "id_1"})], 86),
            "a non-unique index on id under another name": ([(on_id, {"name": "barn_lookup"})], builds),
            "a unique sparse index on id under another name": ([(on_id, {**unique, "sparse": True, "name": "id_s"})],
                                                               builds),
            "a non-unique TTL index on id under another name": ([(on_id, {
                "expireAfterSeconds": 3600, "name": "lookup_ttl"})], builds),
            "a unique index on id with an empty partial filter under another name": ([(on_id, {
                **unique, "partialFilterExpression": {}, "name": "id_pfe"})], builds),
            "a collated unique index on id under another name": ([(on_id, {
                **unique, "collation": en, "name": "id_ci"})], builds),
        })

        # Rows with no id share one too: the index reads a missing id as null, so two of them fail its build.
        await db.barns.insert_many([{"created_by": "u2"}, {"id": None, "created_by": "u3"}])
        report = await inventory.inventory(db)
        assert report["duplicate_ids"] == 1 and report["barns"][0]["id"] is None, report
        assert [r["created_by"] for r in report["barns"][0]["rows"]] == ["u2", "u3"]

        # A collection with a default collation: startup's index takes it, so an index with that collation is the one
        # that identifies as startup's, and one with none (the simple collation) is another index.
        await db.drop_collection("barns")
        await db.create_collection("barns", collation=en)
        report = await asked_and_built({
            "none": ([], builds),
            "the plain unique id_1 a save makes, with the collection's collation": ([(on_id, unique)], builds),
            "a unique index on id under another name, with the collection's collation": ([(on_id, {
                **unique, "name": "barns_id_unique"})], 85),
            "a unique index on id with the simple collation under another name": ([(on_id, {
                **unique, "collation": {"locale": "simple"}, "name": "id_simple"})], builds),
            "a unique id_1 with the simple collation": ([(on_id, {**unique, "collation": {"locale": "simple"}})], 86),
        })
        assert report["collection_collation"]["locale"] == "en", report
    _on_db(mongo_url, scenario)
