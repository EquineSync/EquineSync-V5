"""The sample barn is tagged, and removable to the last row.

Every row a seed run stores carries the tag; the teardown removes every tagged row and the files those rows name,
and nothing else. Mutants of the teardown's filter fail a named test here:

- filter removed (every row matches): ``test_a_look_alike_row_without_the_tag_survives_the_teardown``
- filter widened to the older seed's field: ``test_rows_of_the_older_demo_seed_survive_the_teardown``
"""
from __future__ import annotations

import asyncio

import pytest
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo import InsertOne

from scripts.sample_barn import VERSION, tags, teardown

# The driver's collection methods that store, change or remove no row.
NOT_ROW_WRITES = {
    "aggregate_raw_batches", "count_documents", "create_index", "create_indexes", "create_search_index",
    "create_search_indexes", "distinct", "drop_index", "drop_indexes", "drop_search_index",
    "estimated_document_count", "find", "find_one", "find_raw_batches", "get_io_loop", "index_information",
    "list_indexes", "list_search_indexes", "options", "update_search_index", "watch", "with_options", "wrap",
}

TAG = {"sample_barn": True, "sample_barn_version": VERSION, "demo_seed": True}

# Rows that look like sample rows and are not: none carries ``sample_barn: True``.
LOOK_ALIKES = {
    "barns": [{"id": "barn_lookalike", "name": "A barn with the sample barn's name"}],
    "users": [
        {"id": "user_lookalike", "full_name": "The same name as a sample person"},
        {"id": "user_old_seed", "demo_seed": True, "demo_seed_key": "an-older-seed", "created_by_seed": "older"},
        {"id": "user_text_tag", "sample_barn": "true"},
        {"id": "user_number_tag", "sample_barn": 1},
        {"id": "user_version_only", "sample_barn_version": VERSION},
        {"id": "user_false_tag", "sample_barn": False, "demo_seed": True},
    ],
    "horses": [{"id": "horse_lookalike", "name": "The same name as a sample horse", "storage_key": "kept/photo.jpg"}],
}


@pytest.fixture
def motor(mongo_url, mongo_db):
    """Run a coroutine against the test's database with the async driver, as the app's routes write."""
    def run(work):
        async def main():
            client = AsyncIOMotorClient(mongo_url)
            try:
                return await work(client[mongo_db.name])
            finally:
                client.close()
        return asyncio.run(main())
    return run


def _plant_look_alikes(database) -> None:
    for name, rows in LOOK_ALIKES.items():
        database[name].insert_many([dict(row) for row in rows])


def _clean(row):
    return {key: value for key, value in row.items() if key != "_id"}


# ---- the tag ---------------------------------------------------------------------------------------------

def test_every_row_write_of_the_driver_is_covered():
    """A write the tagger does not know about could store an untagged row. Every public method of the driver's
    collection is either wrapped while tagging is on, or stores no row."""
    public = {name for name in dir(AsyncIOMotorCollection)
              if not name.startswith("_") and callable(getattr(AsyncIOMotorCollection, name))}
    assert public - NOT_ROW_WRITES == set(tags.WRITE_METHODS)
    assert not NOT_ROW_WRITES & set(tags.WRITE_METHODS)


def test_the_tag_names_the_three_fields():
    assert tags.tag_fields() == TAG
    assert tags.TAG_FILTER == {"sample_barn": True}
    assert tags.is_tagged({"sample_barn": True}) and not tags.is_tagged({"sample_barn": "true"})
    assert not tags.is_tagged({"demo_seed": True}) and not tags.is_tagged(None)


def test_an_insert_is_stored_with_the_tag(motor, mongo_db):
    async def work(db):
        one = {"id": "h1", "name": "one"}
        await db.horses.insert_one(one)
        many = [{"id": "h2"}, {"id": "h3"}]
        await db.horses.insert_many(many)
        return one, many

    with tags.tagging(mongo_db.name) as tally:
        one, many = motor(work)
    stored = list(mongo_db.horses.find({}))
    assert len(stored) == 3
    for row in stored:
        assert {key: row[key] for key in TAG} == TAG
    # As with the driver itself, the caller's row gains its _id, and nothing else.
    assert set(one) == {"id", "name", "_id"} and all(set(row) == {"id", "_id"} for row in many)
    assert tally.tagged == {"horses": 3} and tally.foreign == {}


def test_the_insert_hook_sees_each_row_with_its_tag_and_may_add_to_it(motor, mongo_db):
    seen = []

    def hook(collection_name, row):
        seen.append((collection_name, tags.is_tagged(row)))
        if collection_name == "notices":
            row["claimed"] = True

    async def work(database):
        with tags.tagging(database.name, on_insert=hook):
            await database.notices.insert_one({"id": "one"})
            await database.things.insert_many([{"id": "two"}, {"id": "three"}])
        await database.notices.insert_one({"id": "after"})

    motor(work)
    assert seen == [("notices", True), ("things", True), ("things", True)]
    assert mongo_db.notices.find_one({"id": "one"})["claimed"] is True
    assert "claimed" not in mongo_db.things.find_one({"id": "two"})
    assert "claimed" not in mongo_db.notices.find_one({"id": "after"}), "the hook ends with the block"


def test_the_insert_hook_also_sees_a_row_an_upsert_would_insert(motor, mongo_db):
    """A route can queue a row with an upsert. The hook is handed what the row will hold if the upsert inserts;
    what it adds is stored only then, and never where the update writes that field itself."""
    mongo_db.notices.insert_one({"id": "theirs", "kind": "x"})

    def hook(collection_name, row):
        if collection_name == "notices":
            row.setdefault("claimed", True)

    async def work(database):
        with tags.tagging(database.name, on_insert=hook):
            await database.notices.update_one({"id": "new"}, {"$setOnInsert": {"id": "new", "kind": "x"}}, upsert=True)
            await database.notices.update_one({"id": "theirs"}, {"$setOnInsert": {"kind": "y"}}, upsert=True)
            await database.notices.update_one({"id": "set"}, {"$set": {"claimed": "by the update"}}, upsert=True)
            # Written by another operator, or under the field: storing the hook's value too would be refused by
            # the database as two writes to one path.
            await database.notices.update_one({"id": "inc"}, {"$inc": {"claimed": 2}}, upsert=True)
            await database.notices.update_one({"id": "under"}, {"$set": {"claimed.by": "the update"}}, upsert=True)
            await database.things.update_one({"id": "thing"}, {"$set": {"value": 1}}, upsert=True)
            await database.notices.update_one({"id": "new"}, {"$set": {"kind": "z"}})         # no upsert: no hook

    motor(work)
    rows = {row["id"]: row for row in mongo_db.notices.find({})}
    assert rows["new"]["claimed"] is True and rows["new"]["kind"] == "z" and tags.is_tagged(rows["new"])
    assert _clean(rows["theirs"]) == {"id": "theirs", "kind": "x"}, "a row that was already there gains nothing"
    assert rows["set"]["claimed"] == "by the update"
    assert rows["inc"]["claimed"] == 2 and tags.is_tagged(rows["inc"])
    assert rows["under"]["claimed"] == {"by": "the update"} and tags.is_tagged(rows["under"])
    assert "claimed" not in mongo_db.things.find_one({"id": "thing"})


def test_the_update_hook_may_change_an_update_of_the_seeds_own_rows_only(motor, mongo_db):
    """The hook is handed each update that reaches only rows carrying the tag, and what it returns is what runs.
    An update that reaches a row the seed did not make runs as the app wrote it."""
    mongo_db.notices.insert_many([{"id": "ours", "held": True, **TAG}, {"id": "theirs", "held": True}])
    seen = []

    def hook(collection_name, update):
        seen.append(collection_name)
        if collection_name == "notices" and "held" in (update.get("$unset") or {}):
            return {"$set": {**(update.get("$set") or {}), "held": "kept"}}
        return update

    async def work(database):
        with tags.tagging(database.name, on_update=hook):
            await database.notices.update_one({"id": "ours"}, {"$set": {"tries": 1}, "$unset": {"held": ""}})
            await database.notices.update_one({"id": "theirs"}, {"$set": {"tries": 1}, "$unset": {"held": ""}})
            await database.notices.update_many({}, {"$set": {"seen": True}})
            await database.notices.find_one_and_update({"id": "ours"}, {"$set": {"found": True}})
        await database.notices.update_one({"id": "ours"}, {"$unset": {"held": ""}})          # the hook ends with the block

    motor(work)
    rows = {row["id"]: row for row in mongo_db.notices.find({})}
    assert seen == ["notices", "notices"], "the update that reached their row, and the one that reached both, are not handed over"
    assert rows["theirs"]["tries"] == 1 and "held" not in rows["theirs"] and rows["theirs"]["seen"] is True
    assert rows["ours"]["tries"] == 1 and rows["ours"]["found"] is True and "held" not in rows["ours"]


def test_the_update_hook_kept_what_it_was_given_to_keep(motor, mongo_db):
    mongo_db.notices.insert_one({"id": "ours", "held": True, **TAG})

    def hook(collection_name, update):
        return {"$set": {**(update.get("$set") or {}), "held": "kept"}} if "held" in (update.get("$unset") or {}) else update

    async def work(database):
        with tags.tagging(database.name, on_update=hook):
            await database.notices.update_one({"id": "ours"}, {"$set": {"tries": 1}, "$unset": {"held": ""}})

    motor(work)
    assert mongo_db.notices.find_one({"id": "ours"})["held"] == "kept"


def test_an_upsert_is_tagged_only_when_it_inserts(motor, mongo_db):
    mongo_db.settings.insert_one({"id": "shared", "value": 1})

    async def work(db):
        await db.settings.update_one({"id": "shared"}, {"$set": {"value": 2}}, upsert=True)      # updates
        await db.settings.update_one({"id": "new"}, {"$set": {"value": 3}}, upsert=True)         # inserts
        await db.settings.update_one({"id": "also_new"}, {"$set": {"value": 4}, "$setOnInsert": {"made": True}}, True)
        await db.settings.update_many({"id": "many_new"}, {"$set": {"value": 5}}, upsert=True)
        await db.settings.find_one_and_update({"id": "found_new"}, {"$inc": {"value": 1}}, upsert=True)
        await db.settings.update_one({"id": "new"}, {"$set": {"value": 30}})                     # its own row

    with tags.tagging(mongo_db.name) as tally:
        motor(work)
    rows = {row["id"]: row for row in mongo_db.settings.find({})}
    assert _clean(rows["shared"]) == {"id": "shared", "value": 2}, "a row that was already there is never tagged"
    for name in ("new", "also_new", "many_new", "found_new"):
        assert {key: rows[name][key] for key in TAG} == TAG, name
    assert rows["also_new"]["made"] is True and rows["new"]["value"] == 30
    assert tally.foreign == {"settings": 1}, "the one write that reached a row the seed did not make is counted"


def test_a_replace_keeps_the_tag_and_never_adds_it_to_an_existing_row(motor, mongo_db):
    mongo_db.profiles.insert_many([{"id": "theirs", "v": 1}, {"id": "ours", "v": 1, **TAG}])

    async def work(db):
        await db.profiles.replace_one({"id": "theirs"}, {"id": "theirs", "v": 2})
        await db.profiles.replace_one({"id": "ours"}, {"id": "ours", "v": 2})
        await db.profiles.replace_one({"id": "made"}, {"id": "made", "v": 2}, upsert=True)
        await db.profiles.replace_one({"id": "absent"}, {"id": "absent", "v": 2})

    with tags.tagging(mongo_db.name) as tally:
        motor(work)
    rows = {row["id"]: _clean(row) for row in mongo_db.profiles.find({})}
    assert rows == {"theirs": {"id": "theirs", "v": 2}, "ours": {"id": "ours", "v": 2, **TAG},
                    "made": {"id": "made", "v": 2, **TAG}}
    assert tally.foreign == {"profiles": 1}


def test_a_delete_that_reaches_another_row_is_counted(motor, mongo_db):
    mongo_db.tokens.insert_many([{"id": "theirs"}, {"id": "ours", **TAG}])

    async def work(db):
        await db.tokens.delete_one({"id": "ours"})
        await db.tokens.delete_many({"id": {"$in": ["theirs", "gone"]}})
        await db.tokens.find_one_and_delete({"id": "nobody"})

    with tags.tagging(mongo_db.name) as tally:
        motor(work)
    assert mongo_db.tokens.count_documents({}) == 0
    assert tally.foreign == {"tokens": 1}


def test_a_write_the_tagger_cannot_tag_is_refused(motor, mongo_db):
    mongo_db.things.insert_one({"id": "t"})

    async def attempt(db, name):
        if name == "bulk_write":
            await db.things.bulk_write([InsertOne({"id": "b"})])
        elif name == "find_one_and_replace":
            await db.things.find_one_and_replace({"id": "t"}, {"id": "t2"})
        elif name == "pipeline_upsert":
            await db.things.update_one({"id": "p"}, [{"$set": {"v": 1}}], upsert=True)
        elif name == "tag_in_update":
            await db.things.update_one({"id": "p"}, {"$set": {"sample_barn": False}}, upsert=True)
        elif name == "drop":
            await db.things.drop()
        elif name == "rename":
            await db.things.rename("other_things")
        elif name == "aggregate_out":
            await db.things.aggregate([{"$match": {}}, {"$out": "copied_things"}]).to_list(None)

    for name in ("bulk_write", "find_one_and_replace", "pipeline_upsert", "tag_in_update", "drop", "rename",
                 "aggregate_out"):
        with tags.tagging(mongo_db.name):
            with pytest.raises(tags.UncoveredWrite):
                motor(lambda db, name=name: attempt(db, name))
    assert [_clean(row) for row in mongo_db.things.find({})] == [{"id": "t"}]
    assert sorted(mongo_db.list_collection_names()) == ["things"]

    async def read(db):
        return await db.things.aggregate([{"$match": {"id": "t"}}, {"$project": {"_id": 0}}]).to_list(None)

    with tags.tagging(mongo_db.name):
        assert motor(read) == [{"id": "t"}], "an aggregate that only reads is left alone"


def test_tagging_touches_one_database_and_ends_with_the_block(motor, mongo_db, mongo_client):
    other = mongo_client[f"{mongo_db.name}_other"]
    before = {name: getattr(AsyncIOMotorCollection, name) for name in tags.WRITE_METHODS}
    try:
        async def work(db):
            await db.rows.insert_one({"id": "here"})
            await db.client[other.name].rows.insert_one({"id": "elsewhere"})
            await db.client[other.name].rows.bulk_write([InsertOne({"id": "elsewhere_bulk"})])

        assert not tags.tagging_is_on()
        with tags.tagging(mongo_db.name):
            assert tags.tagging_is_on()
            with pytest.raises(RuntimeError):
                with tags.tagging(mongo_db.name):
                    pass
            motor(work)
        assert not tags.tagging_is_on()
        assert {name: getattr(AsyncIOMotorCollection, name) for name in tags.WRITE_METHODS} == before
        assert tags.is_tagged(mongo_db.rows.find_one({"id": "here"}))
        assert [_clean(row) for row in other.rows.find({})] == [{"id": "elsewhere"}, {"id": "elsewhere_bulk"}]

        motor(lambda db: db.rows.insert_one({"id": "after"}))
        assert _clean(mongo_db.rows.find_one({"id": "after"})) == {"id": "after"}, "tagging ended with its block"
    finally:
        mongo_client.drop_database(other.name)


# ---- the teardown ----------------------------------------------------------------------------------------

def _seed_some_rows(motor, mongo_db):
    """Rows stored the way a seed run stores them: by the async driver, with tagging on."""
    async def work(db):
        await db.barns.insert_one({"id": "barn_sample", "name": "A barn with the sample barn's name"})
        await db.users.insert_many([{"id": f"user_sample_{n}"} for n in range(3)])
        await db.horses.insert_one({"id": "horse_sample", "storage_key": "sample/photo-1.jpg"})
        await db.documents.insert_one({"id": "doc_sample", "document_key": "sample/coggins.pdf"})
        await db.audit_log.update_one({"id": "audit_sample"}, {"$set": {"action": "created"}}, upsert=True)

    with tags.tagging(mongo_db.name) as tally:
        motor(work)
    assert tally.foreign == {}


def test_the_teardown_puts_every_collection_back(motor, mongo_db):
    """Every collection, compared row for row: before the seed, and after the teardown."""
    _plant_look_alikes(mongo_db)
    before = teardown.snapshot(mongo_db)

    _seed_some_rows(motor, mongo_db)
    seeded = teardown.snapshot(mongo_db)
    assert seeded != before
    assert teardown.count_tagged(mongo_db) == {"audit_log": 1, "barns": 1, "documents": 1, "horses": 1, "users": 3}
    # Every row that was not there before carries the tag, and no row that was there has changed.
    for name, rows in seeded.items():
        earlier = before.get(name, [])
        assert [row for row in rows if not tags.is_tagged(row)] == earlier, name
        for row in rows:
            if tags.is_tagged(row):
                assert {key: row[key] for key in TAG} == TAG

    deleted = []
    removed = teardown.teardown(mongo_db, delete_file=deleted.append)
    assert removed == {"rows": {"audit_log": 1, "barns": 1, "documents": 1, "horses": 1, "users": 3},
                       "files": 2, "files_failed": 0, "left": {}}
    assert sorted(deleted) == ["sample/coggins.pdf", "sample/photo-1.jpg"]
    assert teardown.snapshot(mongo_db) == before
    assert teardown.count_tagged(mongo_db) == {}


def test_a_look_alike_row_without_the_tag_survives_the_teardown(motor, mongo_db):
    """The mutant test for a filter that is removed. A row with a sample row's name, and no tag, is not a sample
    row."""
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert _clean(mongo_db.barns.find_one({"id": "barn_lookalike"})) == LOOK_ALIKES["barns"][0]
    assert _clean(mongo_db.users.find_one({"id": "user_lookalike"})) == LOOK_ALIKES["users"][0]
    assert _clean(mongo_db.horses.find_one({"id": "horse_lookalike"})) == LOOK_ALIKES["horses"][0]
    assert mongo_db.barns.count_documents({}) == 1 and mongo_db.horses.count_documents({}) == 1


def test_rows_of_the_older_demo_seed_survive_the_teardown(motor, mongo_db):
    """The mutant test for a filter that is widened. The older demo seed tags its rows ``demo_seed``; sample rows
    carry that field too, and it is not what the teardown removes by. Nor is a tag that is only nearly right."""
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    kept = {row["id"]: _clean(row) for row in mongo_db.users.find({})}
    assert kept == {row["id"]: row for row in LOOK_ALIKES["users"]}
    assert mongo_db.users.count_documents({"demo_seed": True}) == 2


def test_the_teardown_removes_every_version(motor, mongo_db):
    mongo_db.horses.insert_one({"id": "older", **TAG, "sample_barn_version": "sample-barn-0"})
    _seed_some_rows(motor, mongo_db)
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert teardown.count_tagged(mongo_db) == {} and mongo_db.horses.count_documents({}) == 0


def test_a_dry_run_removes_nothing_and_says_what_would_go(motor, mongo_db):
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    seeded = teardown.snapshot(mongo_db)
    deleted = []
    would = teardown.teardown(mongo_db, delete_file=deleted.append, dry_run=True)
    assert would == {"rows": {"audit_log": 1, "barns": 1, "documents": 1, "horses": 1, "users": 3},
                     "files": 2, "files_failed": 0, "left": {}}
    assert deleted == [] and teardown.snapshot(mongo_db) == seeded


def test_a_file_that_cannot_be_removed_keeps_its_row_for_the_next_run(motor, mongo_db):
    _seed_some_rows(motor, mongo_db)

    def failing(key):
        if key.endswith(".pdf"):
            raise OSError("the storage service said no")

    first = teardown.teardown(mongo_db, delete_file=failing)
    assert first["files"] == 1 and first["files_failed"] == 1
    assert teardown.count_tagged(mongo_db) == {"documents": 1}, "the row that names the file is still there"
    assert teardown.stored_file_keys(mongo_db) == ["sample/coggins.pdf"]

    second = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert second == {"rows": {"documents": 1}, "files": 1, "files_failed": 0, "left": {}}
    assert teardown.count_tagged(mongo_db) == {}


def test_without_a_way_to_remove_files_their_rows_are_kept(motor, mongo_db):
    """A row is the only record of where its file is. It is never removed while the file is still there."""
    _seed_some_rows(motor, mongo_db)
    removed = teardown.teardown(mongo_db)
    assert removed["files"] == 0 and removed["files_failed"] == 2
    assert teardown.count_tagged(mongo_db) == {"documents": 1, "horses": 1}


def test_the_teardown_leaves_no_row_of_its_own(motor, mongo_db):
    _plant_look_alikes(mongo_db)
    before = teardown.snapshot(mongo_db)
    _seed_some_rows(motor, mongo_db)
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    teardown.teardown(mongo_db, delete_file=lambda key: None)      # a second run finds nothing and changes nothing
    assert teardown.snapshot(mongo_db) == before


# ---- rows a running server stored by itself --------------------------------------------------------------

# Rows with no tag, stored the way a server that runs against the sample barn stores them. Some name the sample
# barn or a sample account of ``_seed_some_rows``; the rest name another barn or account, or nothing.
SERVER_ROWS = {
    "tasks": [{"id": "task_1", "barn_id": "barn_sample", "title": "text-that-is-never-reported"},
              {"id": "task_2", "barn_id": "barn_sample"},
              {"id": "task_elsewhere", "barn_id": "barn_lookalike"},
              {"id": "task_nowhere"}],
    "user_sessions": [{"id": "session_1", "user_id": "user_sample_0"},
                      {"id": "session_elsewhere", "user_id": "user_lookalike"}],
    # One row that names both is one row.
    "notifications": [{"id": "notice_1", "barn_id": "barn_sample", "user_id": "user_sample_1"}],
    # A row that names a sample barn in some other field is not counted: two fields are the whole rule.
    "audit_log": [{"id": "audit_other_field", "resource_id": "barn_sample", "actor_id": "user_sample_0"}],
    "horses": [{"id": "horse_elsewhere", "barn_id": "barn_lookalike"}],
}
LEFT = {"notifications": 1, "tasks": 2, "user_sessions": 1}


def _store_server_rows(database) -> None:
    for name, rows in SERVER_ROWS.items():
        database[name].insert_many([dict(row) for row in rows])


def _untagged(database):
    return teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}})


def test_the_ids_of_the_sample_barns_and_accounts_are_read_from_the_tagged_rows_only(motor, mongo_db):
    _plant_look_alikes(mongo_db)
    assert teardown.sample_ids(mongo_db) == {"barn_id": [], "user_id": []}
    _seed_some_rows(motor, mongo_db)
    assert teardown.sample_ids(mongo_db) == {"barn_id": ["barn_sample"],
                                             "user_id": ["user_sample_0", "user_sample_1", "user_sample_2"]}


def test_untagged_rows_that_name_a_sample_barn_or_account_are_counted_by_collection(motor, mongo_db):
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    assert teardown.count_left(mongo_db) == {}
    _store_server_rows(mongo_db)
    assert teardown.count_left(mongo_db) == LEFT
    # A tagged row that names the sample barn is the seed's own, and is removed, so it is not counted here.
    mongo_db.tasks.insert_one({"id": "task_ours", "barn_id": "barn_sample", **TAG})
    assert teardown.count_left(mongo_db) == LEFT


def test_with_no_sample_barn_nothing_is_counted_as_left(mongo_db):
    _plant_look_alikes(mongo_db)
    _store_server_rows(mongo_db)
    assert teardown.count_left(mongo_db) == {}
    assert teardown.teardown(mongo_db, delete_file=lambda key: None)["left"] == {}


def test_the_teardown_counts_those_rows_and_leaves_every_one_of_them(motor, mongo_db):
    """The ids are read before the tagged rows go: afterwards no row says which barn was the sample's. The rows
    themselves are not removed, and neither is a row that names another barn or account."""
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    untagged = _untagged(mongo_db)

    would = teardown.teardown(mongo_db, delete_file=lambda key: None, dry_run=True)
    assert would["left"] == LEFT and _untagged(mongo_db) == untagged

    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert removed["left"] == LEFT
    assert removed["rows"] == {"audit_log": 1, "barns": 1, "documents": 1, "horses": 1, "users": 3}
    assert _untagged(mongo_db) == untagged, "no row without the tag was removed or changed"
    assert teardown.count_tagged(mongo_db) == {}
    assert teardown.count_left(mongo_db) == {}, "with the tagged barns gone, nothing says whose those rows were"


def test_those_rows_are_counted_before_anything_is_removed(motor, mongo_db, monkeypatch):
    """A count that fails stops a removal that has removed nothing and deleted no file: afterwards the tagged
    rows are all still there to be counted and removed by the next run."""
    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    before = teardown.snapshot(mongo_db)
    deleted = []

    def fails(database, ids=None):
        raise RuntimeError("the count could not be read")
    with monkeypatch.context() as patched:
        patched.setattr(teardown, "count_left", fails)
        with pytest.raises(RuntimeError):
            teardown.teardown(mongo_db, delete_file=deleted.append)
    assert deleted == [] and teardown.snapshot(mongo_db) == before

    seen = []
    counted = teardown.count_left

    def watched(database, ids=None):
        seen.append(teardown.count_tagged(database))
        return counted(database, ids)
    monkeypatch.setattr(teardown, "count_left", watched)
    removed = teardown.teardown(mongo_db, delete_file=deleted.append)
    assert seen == [removed["rows"]], "every tagged row was still there when the count was taken"
    assert removed["left"] == LEFT and sorted(deleted) == ["sample/coggins.pdf", "sample/photo-1.jpg"]


def test_what_is_reported_about_those_rows_is_counts_and_collection_names(motor, mongo_db):
    from scripts.sample_barn import run as running

    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    left = teardown.teardown(mongo_db, delete_file=lambda key: None)["left"]
    assert set(left) <= set(SERVER_ROWS) and all(isinstance(count, int) for count in left.values())
    lines = running.left_lines(left)
    assert lines[0].endswith("4 in 3 collections.")
    assert lines[1:] == ["  notifications: 1", "  tasks: 2", "  user_sessions: 1"]
    said = "\n".join(lines)
    for rows in SERVER_ROWS.values():
        for row in rows:
            assert not any(str(value) in said for key, value in row.items() if key != "_id")
    assert running.left_lines({}) == []
