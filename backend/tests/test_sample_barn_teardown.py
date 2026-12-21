"""The sample barn is tagged, and removable to the last row.

Every row a seed run stores carries the tag; the teardown removes every tagged row and the files those rows name,
and nothing else. Mutants of the teardown's filter fail a named test here:

- filter removed (every row matches): ``test_a_look_alike_row_without_the_tag_survives_the_teardown``
- filter widened to the older seed's field: ``test_rows_of_the_older_demo_seed_survive_the_teardown``
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo import InsertOne

from scripts.sample_barn import VERSION, kept, tags, teardown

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


#: What a teardown with no row a server stored, no barn maker recorded and no plan says about the sweep, what it
#: kept and the rows of a plan.
NOTHING_SWEPT = {"swept": {}, "kept": {}, "plans": {}}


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
                       "files": 2, "files_failed": 0, "left": {}, **NOTHING_SWEPT}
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
                     "files": 2, "files_failed": 0, "left": {}, **NOTHING_SWEPT}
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
    assert second == {"rows": {"documents": 1}, "files": 1, "files_failed": 0, "left": {}, **NOTHING_SWEPT}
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
    # A collection of the sweep: the rows that name the sample barn go, the others stay.
    "tasks": [{"id": "task_1", "barn_id": "barn_sample", "title": "text-that-is-never-reported"},
              {"id": "task_2", "barn_id": "barn_sample"},
              {"id": "task_elsewhere", "barn_id": "barn_lookalike"},
              {"id": "task_nowhere"}],
    # A session of an account the seed made goes with the account; another account's stays.
    teardown.SESSIONS: [{"id": "session_1", "user_id": "user_sample_0"},
                        {"id": "session_elsewhere", "user_id": "user_lookalike"}],
    # One row that names both is one row, and it is swept. A row that names only a sample account is not swept.
    "notifications": [{"id": "notice_1", "barn_id": "barn_sample", "user_id": "user_sample_1"},
                      {"id": "notice_2", "user_id": "user_sample_1"}],
    # Not a collection of the sweep: counted, and left.
    "pasture_notes": [{"id": "note_1", "barn_id": "barn_sample"}],
    # An audit row is never swept. One that names a sample barn in some other field is not counted either: two
    # fields are the whole rule.
    "audit_log": [{"id": "audit_1", "barn_id": "barn_sample"},
                  {"id": "audit_other_field", "resource_id": "barn_sample", "actor_id": "user_sample_0"}],
    "horses": [{"id": "horse_elsewhere", "barn_id": "barn_lookalike"}],
}
#: What names a sample barn or account before the removal, by collection.
NAMING = {"audit_log": 1, "notifications": 2, "pasture_notes": 1, teardown.SESSIONS: 1, "tasks": 2}
#: What the sweep takes, and what it leaves.
SWEPT = {"notifications": 1, teardown.SESSIONS: 1, "tasks": 2}
LEFT = {"audit_log": 1, "notifications": 1, "pasture_notes": 1}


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
    assert teardown.count_left(mongo_db) == NAMING
    # A tagged row that names the sample barn is the seed's own, and is removed, so it is not counted here.
    mongo_db.tasks.insert_one({"id": "task_ours", "barn_id": "barn_sample", **TAG})
    assert teardown.count_left(mongo_db) == NAMING


def test_with_no_sample_barn_nothing_is_counted_swept_or_left(mongo_db):
    _plant_look_alikes(mongo_db)
    _store_server_rows(mongo_db)
    untagged = _untagged(mongo_db)
    assert teardown.count_left(mongo_db) == {}
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert removed["left"] == {} and removed["swept"] == {}
    assert _untagged(mongo_db) == untagged


def test_the_teardown_sweeps_the_rows_a_server_stored_for_the_barn_and_counts_what_it_leaves(motor, mongo_db):
    """The ids are read before the tagged rows go: afterwards no row says which barn was the sample's. Of the rows
    without the tag, the sweep takes those of its collections that name the sample barn and the sessions of the
    sample accounts; every other row stays, a row that names another barn or account among them."""
    _plant_look_alikes(mongo_db)
    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    untagged = _untagged(mongo_db)

    would = teardown.teardown(mongo_db, delete_file=lambda key: None, dry_run=True)
    assert would["left"] == LEFT and would["swept"] == SWEPT and _untagged(mongo_db) == untagged

    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert removed["left"] == LEFT and removed["swept"] == SWEPT
    assert removed["rows"] == {"audit_log": 1, "barns": 1, "documents": 1, "horses": 1, "users": 3}
    gone = {("tasks", "task_1"), ("tasks", "task_2"), (teardown.SESSIONS, "session_1"), ("notifications", "notice_1")}
    expected = {name: [row for row in rows if (name, row["id"]) not in gone] for name, rows in untagged.items()}
    assert _untagged(mongo_db) == {name: rows for name, rows in expected.items() if rows}
    assert teardown.count_tagged(mongo_db) == {}
    assert teardown.count_left(mongo_db) == {}, "with the tagged barns gone, nothing says whose those rows were"


def test_those_rows_are_counted_before_anything_is_removed(motor, mongo_db, monkeypatch):
    """A count that fails stops a removal that has removed nothing and deleted no file: afterwards the tagged
    rows are all still there to be counted and removed by the next run."""
    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    before = teardown.snapshot(mongo_db)
    deleted = []

    def fails(database, ids=None, **leaving):
        raise RuntimeError("the count could not be read")
    with monkeypatch.context() as patched:
        patched.setattr(teardown, "count_left", fails)
        with pytest.raises(RuntimeError):
            teardown.teardown(mongo_db, delete_file=deleted.append)
    assert deleted == [] and teardown.snapshot(mongo_db) == before

    seen = []
    counted = teardown.count_left

    def watched(database, ids=None, **leaving):
        seen.append((teardown.count_tagged(database), counted(database)))
        return counted(database, ids, **leaving)
    monkeypatch.setattr(teardown, "count_left", watched)
    removed = teardown.teardown(mongo_db, delete_file=deleted.append)
    assert seen[0] == (removed["rows"], NAMING), "every row was still there when the count was taken"
    assert removed["left"] == LEFT and sorted(deleted) == ["sample/coggins.pdf", "sample/photo-1.jpg"]


def test_what_is_reported_about_those_rows_is_counts_and_collection_names(motor, mongo_db):
    from scripts.sample_barn import run as running

    _seed_some_rows(motor, mongo_db)
    _store_server_rows(mongo_db)
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    left, swept = removed["left"], removed["swept"]
    assert set(left) | set(swept) <= set(SERVER_ROWS)
    assert all(isinstance(count, int) for count in [*left.values(), *swept.values()])
    lines = running.left_lines(left)
    assert lines[0].endswith("3 in 3 collections.")
    assert lines[1:] == ["  audit_log: 1", "  notifications: 1", "  pasture_notes: 1"]
    said = "\n".join(lines + running.swept_lines(swept))
    assert running.swept_lines(swept)[0].endswith("4 in 3 collections.")
    assert running.swept_lines(swept)[1:] == ["  notifications: 1", f"  {teardown.SESSIONS}: 1", "  tasks: 2"]
    assert "would be removed" in running.swept_lines(swept, would=True)[0]
    for rows in SERVER_ROWS.values():
        for row in rows:
            assert not any(str(value) in said for key, value in row.items() if key != "_id")
    assert running.left_lines({}) == [] and running.swept_lines({}) == []


# ---- the sweep -------------------------------------------------------------------------------------------

#: The collections of a plan or a comp: never swept, and no untagged row of them is ever removed.
PLAN_COLLECTIONS = ("account_subscriptions", "account_usage_limits", "billing_actions", "subscriptions")
#: What the sweep never takes: a barn, a plan or a comp, an account, an audit row.
NEVER_SWEPT = ("barns", "barn", *PLAN_COLLECTIONS, "payments", "users", "audit_log", "backlog_audit_events",
               "horse_ledger_audit", "sms_consent_records", "plans", "subscription_plans")


def test_the_sweep_is_one_fixed_list_and_takes_no_barn_plan_account_or_audit_row():
    assert list(teardown.SWEPT) == sorted(set(teardown.SWEPT)), "named once each, in one place"
    assert not set(teardown.SWEPT) & set(NEVER_SWEPT)
    assert teardown.SESSIONS not in teardown.SWEPT and kept.COLLECTION not in teardown.SWEPT
    assert teardown.MEMBERSHIPS in teardown.SWEPT
    assert sorted(teardown.PLAN_COLLECTIONS) == sorted(PLAN_COLLECTIONS) and teardown.AUDIT == "audit_log"
    assert not {*teardown.PLAN_COLLECTIONS, teardown.AUDIT} & set(teardown.SWEPT)


# ---- what a refresh keeps -----------------------------------------------------------------------------------

#: A barn maker the seed recorded, with the barn it made: the rows the seed's run wrote (tagged), and the rows a
#: platform administrator's comp wrote before that (untagged), as measured on the app's comp and barn creation.
MAKER, BARN, WORKSPACE = "user_maker", "barn_kept", "barn_workspace"


def _made_barn(database, slot="first", maker=MAKER, barn=BARN):
    kept.record_account(database, slot, maker)
    kept.record_barn(database, slot, barn)
    database.users.insert_one({"id": maker, "barn_id": barn, **TAG})
    database.barns.insert_one({"id": barn, "subscription_tier_code": "a tier", **TAG})
    database[teardown.MEMBERSHIPS].insert_one({"id": f"member_{maker}", "barn_id": barn, "account_id": barn,
                                               "user_id": maker, **TAG})
    for name in kept.PLAN_ROWS:
        database[name].insert_one({"id": f"{name}_{barn}", "account_id": barn, **TAG})
    for action in kept.MADE_AUDIT:
        database[teardown.AUDIT].insert_one({"id": f"audit_{action}_{barn}", "action": action, "barn_id": barn, **TAG})


def _comp(database, maker=MAKER, barn=BARN):
    """The untagged rows a comp leaves for a barn maker once the barn is made."""
    database.subscriptions.insert_one({"id": f"plan_{barn}", "barn_id": barn, "owner_user_id": maker})
    database.billing_actions.insert_one({"id": f"comp_{maker}", "barn_id": WORKSPACE, "owner_user_id": maker})
    database.barns.insert_one({"id": f"{WORKSPACE}_{maker}", "owner_user_id": maker, "plan_moved_to_barn_id": barn})
    database.audit_log.insert_one({"id": f"audit_comp_{maker}", "action": "comp"})


def _the_rest(database, maker=MAKER, barn=BARN):
    """Tagged rows of the same run that a refresh does not keep: the barn's horse, the maker's session and
    preferences, another account and its membership."""
    database.horses.insert_one({"id": "horse_in_the_barn", "barn_id": barn, **TAG})
    database[teardown.SESSIONS].insert_one({"id": "session_maker", "user_id": maker, **TAG})
    database.notification_preferences.insert_one({"id": "quiet_maker", "user_id": maker, **TAG})
    database.users.insert_one({"id": "user_invited", "barn_id": barn, **TAG})
    database[teardown.MEMBERSHIPS].insert_one({"id": "member_invited", "barn_id": barn, "user_id": "user_invited",
                                               **TAG})
    database[teardown.AUDIT].insert_one({"id": "audit_horse_added", "action": "horse.created", "barn_id": barn, **TAG})
    database[teardown.AUDIT].insert_one({"id": "audit_made_elsewhere", "action": kept.MADE_AUDIT[0],
                                         "barn_id": "barn_lookalike", **TAG})


def _keep_rows(database):
    return {name: sorted(_clean(row)["id"] if "id" in row else _clean(row)["slot"]
                         for row in database[name].find({"$and": [tags.TAG_FILTER, selector]}))
            for name, selector in kept.keep_set(database).items()}


def test_the_keep_set_is_each_barn_makers_record_account_barn_membership_and_plan_rows(mongo_db):
    """The one exception to a refresh, defined in one place (``kept.keep_set``)."""
    assert kept.keep_set(mongo_db) == {}
    kept.record_account(mongo_db, "second", "user_waiting")       # signed up; the barn's creation was refused
    assert kept.keep_set(mongo_db) == {kept.COLLECTION: {"slot": {"$in": ["second"]}},
                                       "users": {"id": {"$in": ["user_waiting"]}}}
    _made_barn(mongo_db)
    _the_rest(mongo_db)
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", MAKER, BARN),
                                     "second": kept.Maker("second", "user_waiting", None)}
    assert kept.keep_set(mongo_db) == {
        kept.COLLECTION: {"slot": {"$in": ["first", "second"]}},
        "users": {"id": {"$in": [MAKER, "user_waiting"]}},
        "barns": {"id": {"$in": [BARN]}},
        teardown.MEMBERSHIPS: {"$or": [{"barn_id": BARN, "user_id": MAKER}]},
        "account_subscriptions": {"account_id": {"$in": [BARN]}},
        "account_usage_limits": {"account_id": {"$in": [BARN]}},
        teardown.AUDIT: {"barn_id": {"$in": [BARN]}, "action": {"$in": list(kept.MADE_AUDIT)}}}
    assert _keep_rows(mongo_db) == {kept.COLLECTION: ["first", "second"], "users": [MAKER],
                                    "barns": [BARN], teardown.MEMBERSHIPS: [f"member_{MAKER}"],
                                    "account_subscriptions": [f"account_subscriptions_{BARN}"],
                                    "account_usage_limits": [f"account_usage_limits_{BARN}"],
                                    teardown.AUDIT: sorted(f"audit_{action}_{BARN}" for action in kept.MADE_AUDIT)}
    assert all(tags.is_tagged(row) for row in mongo_db[kept.COLLECTION].find({}))


def test_a_refresh_keeps_the_keep_set_and_every_untagged_plan_row_and_removes_the_rest(mongo_db):
    _made_barn(mongo_db)
    _comp(mongo_db)
    _the_rest(mongo_db)
    keep = {name: [_clean(row) for row in mongo_db[name].find({"$and": [tags.TAG_FILTER, selector]})]
            for name, selector in kept.keep_set(mongo_db).items()}
    untagged = _untagged(mongo_db)
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert removed["rows"] == {"horses": 1, teardown.SESSIONS: 1, "notification_preferences": 1, "users": 1,
                               teardown.MEMBERSHIPS: 1, teardown.AUDIT: 2}
    assert removed["kept"] == {name: len(rows) for name, rows in keep.items()}
    assert removed["plans"] == {"barns": 1, "billing_actions": 1, "subscriptions": 1}
    assert {name: [_clean(row) for row in mongo_db[name].find(tags.TAG_FILTER)]
            for name in teardown.count_tagged(mongo_db)} == keep, "the kept rows are unchanged"
    assert _untagged(mongo_db) == untagged, "no untagged row is touched"
    # A second refresh keeps the same, and finds nothing else.
    again = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert again["rows"] == {} and again["kept"] == removed["kept"]


def test_everything_removes_kept_rows_and_preserves_untagged_plan_and_audit_rows(mongo_db):
    from scripts.sample_barn import run as running

    _made_barn(mongo_db)
    _comp(mongo_db)
    _the_rest(mongo_db)
    untagged = _untagged(mongo_db)
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=True)
    assert teardown.count_tagged(mongo_db) == {} and removed["kept"] == {}
    assert removed["rows"][kept.COLLECTION] == 1 and removed["rows"]["users"] == 2
    assert _untagged(mongo_db) == untagged
    # The comp's rows stay, pointing at a barn and an account that are gone: the report lists them by collection.
    assert removed["plans"] == {"barns": 1, "billing_actions": 1, "subscriptions": 1}
    lines = running.plans_lines(removed["plans"], everything=True)
    assert lines[0].endswith("needs a new plan before its barn can be made where payment comes before access.")
    assert "3 in 3 collections" in lines[0]
    assert lines[1:] == ["  barns: 1", "  billing_actions: 1", "  subscriptions: 1"]
    assert not any(value in "\n".join(lines) for value in (MAKER, BARN, WORKSPACE))


def test_teardown_all_reports_surviving_mirrors_for_owned_workspaces(mongo_db):
    _made_barn(mongo_db)
    _comp(mongo_db)
    workspace = f"{WORKSPACE}_{MAKER}"
    other_workspace = "acct_owner_unrelated"
    mongo_db.barns.update_one({"id": workspace}, {"$set": {"account_type": "individual_owner"}})
    mongo_db.barns.insert_one({"id": other_workspace, "owner_user_id": "unrelated"})
    # Also own a regular barn outside this seed. Ownership alone is insufficient.
    other_barn = "barn_owned_but_unrelated"
    mongo_db.barns.insert_one({"id": other_barn, "owner_user_id": MAKER})
    for name in kept.PLAN_ROWS:
        mongo_db[name].insert_many([
            {"id": f"untagged_mirror_{index}", "account_id": account_id}
            for index, account_id in enumerate((BARN, workspace, other_workspace, other_barn))
        ])
    untouched = _untagged(mongo_db)

    for dry_run in (True, False):
        report = teardown.teardown(mongo_db, everything=True, dry_run=dry_run)
        assert {name: report["plans"].get(name) for name in kept.PLAN_ROWS} == dict.fromkeys(kept.PLAN_ROWS, 2)
        assert all(name not in report["swept"] for name in kept.PLAN_ROWS)
        assert _untagged(mongo_db) == untouched


@pytest.mark.parametrize("everything", [False, True], ids=["refresh", "everything"])
@pytest.mark.parametrize("name", teardown.SWEPT)
def test_each_collection_of_the_sweep_loses_the_rows_that_name_a_kept_barn_too(mongo_db, name, everything):
    _made_barn(mongo_db)
    mongo_db[name].insert_many([{"id": "row_in_the_barn", "barn_id": BARN},
                                {"id": "row_elsewhere", "barn_id": "barn_lookalike"}])
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything)
    assert removed["swept"].get(name) == 1
    assert [row["id"] for row in mongo_db[name].find({"id": {"$in": ["row_in_the_barn", "row_elsewhere"]}})] == [
        "row_elsewhere"]


@pytest.mark.parametrize("everything", [False, True], ids=["refresh", "everything"])
def test_the_sweep_takes_the_correction_records_of_a_sample_barns_records(mongo_db, everything):
    """FF-43-R004 PR 3b and 3c: a correction record goes when the record it corrects goes (the owner, 20 Dec, #1672).
    The sweep takes a sample barn's messages and task completions, so it takes the correction records of those too:
    the ones whose record is in the barn (``target.barn_id``), kept or not. Another barn's stay, and so do the records
    of a type the sweep doesn't take (an expense). A tagged record goes with the tagged rows, not by the sweep."""
    _made_barn(mongo_db)
    mongo_db[teardown.CORRECTIONS].insert_many([
        {"id": "cr_in_the_barn", "kind": "message", "target": {"resource_type": "message", "id": "m1", "barn_id": BARN}},
        {"id": "cr_elsewhere", "kind": "message",
         "target": {"resource_type": "message", "id": "m2", "barn_id": "barn_lookalike"}},
        {"id": "cr_an_expense", "kind": "expense", "target": {"resource_type": "expense", "id": "e1", "barn_id": BARN}},
        {"id": "cr_tagged", "kind": "message", tags.TAG_FIELD: True,
         "target": {"resource_type": "message", "id": "m3", "barn_id": BARN}},
        {"id": "cr_an_outcome", "kind": "care_task_outcome",
         "target": {"resource_type": "task_completion", "id": "c1", "barn_id": BARN}}])
    would = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything, dry_run=True)
    assert would["swept"].get(teardown.CORRECTIONS) == 2
    assert mongo_db[teardown.CORRECTIONS].count_documents({}) == 5
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything)
    assert removed["swept"].get(teardown.CORRECTIONS) == 2
    assert sorted(row["id"] for row in mongo_db[teardown.CORRECTIONS].find({})) == ["cr_an_expense", "cr_elsewhere"]


def test_the_teardown_names_the_correction_records_as_the_app_does():
    from core import corrections
    assert teardown.CORRECTIONS == corrections.COLLECTION
    assert teardown.CORRECTIONS not in teardown.SWEPT   # swept by the barn of the record it corrects, not its own
    # The types whose records the sweep takes: a type whose rows it takes, widened as each kind moves (3b: messages;
    # 3c: a care-task outcome's task completions).
    assert teardown.CORRECTED_TYPES == {"message": "messages", "task_completion": "task_completions"}
    assert set(teardown.CORRECTED_TYPES.values()) <= set(teardown.SWEPT)
    assert set(teardown.CORRECTED_TYPES) <= set(corrections.KIND_TARGETS["message"]) | set(
        corrections.KIND_TARGETS["care_task_outcome"])
    assert {corrections.KEPT_WITH[name] for name in teardown.CORRECTED_TYPES.values()} == set(teardown.CORRECTED_TYPES)
    # PR 3e (the lead, #1672): the types the teardown removes only as tagged rows, whose records go with them by id.
    assert teardown.TAGGED_TARGETS == {"rider": "riders", "user": "users"}
    assert not set(teardown.TAGGED_TARGETS.values()) & set(teardown.SWEPT)
    assert set(teardown.TAGGED_TARGETS) == set(corrections.KIND_TARGETS["barn_age"]) | set(
        corrections.KIND_TARGETS["birthdate"])
    assert {corrections.KEPT_WITH[name] for name in teardown.TAGGED_TARGETS.values()} == set(teardown.TAGGED_TARGETS)


class _Recording:
    """The test's database, recording each delete_many (collection, selector) in ``order`` and calling ``after`` once
    it is done."""

    def __init__(self, database, order, after=None):
        self._database, self._order, self._after = database, order, after

    def __getitem__(self, name):
        database, order, after = self._database, self._order, self._after

        class Recorded:
            def delete_many(self, selector, *args, **kwargs):
                order.append((name, selector))
                result = database[name].delete_many(selector, *args, **kwargs)
                if after:
                    after(name, selector)
                return result

            def __getattr__(self, attribute):
                return getattr(database[name], attribute)
        return Recorded()

    def __getattr__(self, attribute):
        return getattr(self._database, attribute)


def _name_only_records(database):
    """A tagged rider and a tagged account of the sample's, an untagged rider in its barn, and correction records of
    each, of the barn maker's account, of a rider elsewhere, and of another type of record whose id is the tagged
    account's (FF-43-R004 PR 3e)."""
    database.riders.insert_many([{"id": "rider_sample", "barn_id": BARN, **TAG},
                                 {"id": "rider_untagged", "barn_id": BARN}])
    database.users.insert_one({"id": "user_sample", "barn_id": BARN, **TAG})

    def record(record_id, kind, resource_type, target_id, **extra):
        return {"id": record_id, "kind": kind, **extra,
                "target": {"resource_type": resource_type, "id": target_id, "barn_id": BARN}}
    database[teardown.CORRECTIONS].insert_many([
        record("cr_rider", "barn_age", "rider", "rider_sample"),
        record("cr_account", "birthdate", "user", "user_sample"),
        record("cr_maker", "birthdate", "user", MAKER),
        record("cr_untagged_rider", "barn_age", "rider", "rider_untagged"),
        record("cr_rider_elsewhere", "barn_age", "rider", "rider_elsewhere"),
        record("cr_tagged", "barn_age", "rider", "rider_sample", **TAG),
        record("cr_expense_same_id", "expense", "expense", "user_sample")])


@pytest.mark.parametrize("everything", [False, True], ids=["refresh", "everything"])
def test_the_teardown_takes_the_correction_records_of_the_tagged_riders_and_accounts_it_removes(mongo_db, everything):
    """FF-43-R004 PR 3e (the lead, #1672): a record goes when the row it corrects goes. The teardown removes the tagged
    riders (the lessons pack's) and accounts, so their records go too, matched by the target's type and id. The kept
    barn maker's account stays on a refresh, and so does its record; an untagged rider stays, and so does its. A tagged
    record goes with the tagged rows, as before."""
    _made_barn(mongo_db)
    _name_only_records(mongo_db)
    would = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything, dry_run=True)
    assert would["swept"].get(teardown.CORRECTIONS) == (3 if everything else 2)
    assert mongo_db[teardown.CORRECTIONS].count_documents({}) == 7
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything)
    assert removed["swept"].get(teardown.CORRECTIONS) == (3 if everything else 2)
    assert sorted(row["id"] for row in mongo_db[teardown.CORRECTIONS].find({})) == (
        ["cr_expense_same_id", "cr_rider_elsewhere", "cr_untagged_rider"] if everything
        else ["cr_expense_same_id", "cr_maker", "cr_rider_elsewhere", "cr_untagged_rider"])
    assert (mongo_db.users.find_one({"id": MAKER}) is None) == everything   # the kept account stays on a refresh


def test_the_records_of_the_tagged_riders_and_accounts_go_before_those_rows(mongo_db):
    """Before the rows they correct: a run that stops part-way still finds the tagged rows, and their ids, again."""
    _made_barn(mongo_db)
    _name_only_records(mongo_db)
    order = []
    teardown.teardown(_Recording(mongo_db, order), delete_file=lambda key: None)
    by_id = [index for index, (name, selector) in enumerate(order)
             if name == teardown.CORRECTIONS and "target.id" in repr(selector)]
    rows = [index for index, (name, _selector) in enumerate(order) if name in ("riders", "users")]
    assert by_id and rows and by_id[0] < min(rows)
    assert sorted(row["id"] for row in mongo_db[teardown.CORRECTIONS].find({})) == [
        "cr_expense_same_id", "cr_maker", "cr_rider_elsewhere", "cr_untagged_rider"]


def test_a_record_saved_while_the_teardown_runs_still_goes_with_its_row(mongo_db):
    """A running server may save a correction of a sample rider after its records were taken and before the rider
    goes: it is taken after the rows too, by the ids read before, so none outlives its row."""
    _made_barn(mongo_db)
    _name_only_records(mongo_db)
    order = []

    def saved_meanwhile(name, selector):
        if name == teardown.CORRECTIONS and "target.id" in repr(selector) and not mongo_db.late.find_one({}):
            mongo_db.late.insert_one({"done": True})
            mongo_db[teardown.CORRECTIONS].insert_one(
                {"id": "cr_saved_meanwhile", "kind": "barn_age",
                 "target": {"resource_type": "rider", "id": "rider_sample", "barn_id": BARN}})
    removed = teardown.teardown(_Recording(mongo_db, order, after=saved_meanwhile), delete_file=lambda key: None)
    assert removed["swept"].get(teardown.CORRECTIONS) == 3
    assert sorted(row["id"] for row in mongo_db[teardown.CORRECTIONS].find({})) == [
        "cr_expense_same_id", "cr_maker", "cr_rider_elsewhere", "cr_untagged_rider"]


def test_a_tagged_rider_kept_for_a_file_it_names_keeps_its_record(mongo_db):
    """A row whose stored file couldn't be removed stays for a later run to find the file again; so does its record."""
    _made_barn(mongo_db)
    _name_only_records(mongo_db)
    mongo_db.riders.update_one({"id": "rider_sample"}, {"$set": {"storage_key": "riders/rider_sample.jpg"}})

    def fails(key):
        raise RuntimeError("synthetic storage failure")
    removed = teardown.teardown(mongo_db, delete_file=fails)
    assert removed["files_failed"] == 1
    assert mongo_db.riders.find_one({"id": "rider_sample"}) is not None
    assert sorted(row["id"] for row in mongo_db[teardown.CORRECTIONS].find({})) == [
        "cr_expense_same_id", "cr_maker", "cr_rider", "cr_rider_elsewhere", "cr_untagged_rider"]


def test_the_sweep_takes_the_correction_records_last():
    """A correction saved between two steps of the sweep leaves no record behind: the records go after the rows they
    correct, so one saved before its message or completion went is taken with the rest, and none can be saved after
    (the corrected row is gone)."""
    order = []

    class Collection:
        def __init__(self, name):
            self.name = name

        def delete_many(self, selector):
            order.append(self.name)
            return type("Result", (), {"deleted_count": 0})()

    class Database:
        def __getitem__(self, name):
            return Collection(name)
    teardown.sweep(Database(), [BARN], {}, ["acct_1"])
    assert order[-1] == teardown.CORRECTIONS
    assert set(teardown.CORRECTED_TYPES.values()) <= set(order[:-1])


def test_a_refresh_sweeps_an_outside_accounts_membership_and_keeps_its_account_and_the_makers_sessions(mongo_db):
    _made_barn(mongo_db)
    _the_rest(mongo_db)
    mongo_db.users.insert_one({"id": "user_outside", "barn_id": BARN})
    mongo_db[teardown.MEMBERSHIPS].insert_one({"id": "member_outside", "barn_id": BARN, "user_id": "user_outside"})
    mongo_db[teardown.SESSIONS].insert_many([{"id": "session_capture", "user_id": MAKER},
                                             {"id": "session_invited", "user_id": "user_invited"}])
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert removed["swept"] == {teardown.MEMBERSHIPS: 1, teardown.SESSIONS: 1}
    assert mongo_db.users.count_documents({"id": "user_outside"}) == 1, "no account goes"
    assert [row["id"] for row in mongo_db[teardown.MEMBERSHIPS].find({})] == [f"member_{MAKER}"]
    # The kept barn maker's own session, stored at a capture, is left to expire; a removed account's goes.
    assert [row["id"] for row in mongo_db[teardown.SESSIONS].find({})] == ["session_capture"]
    assert removed["left"] == {teardown.SESSIONS: 1, "users": 1}


@pytest.mark.parametrize("everything", [False, True], ids=["refresh", "everything"])
def test_a_row_the_keep_set_names_goes_only_with_everything_even_without_the_tag(mongo_db, everything):
    """A barn maker's own membership of the barn it made is in the keep set. One without the tag (a running server
    wrote it) is not swept by a refresh and is counted as left, and the kept barn is not said to hold it: the keep
    set, and nothing beside it, says what a refresh keeps. With ``everything`` the barn goes, and the sweep takes
    the membership with it."""
    _made_barn(mongo_db)
    mongo_db[teardown.MEMBERSHIPS].delete_one({"id": f"member_{MAKER}"})
    mongo_db[teardown.MEMBERSHIPS].insert_one({"id": "member_maker_untagged", "barn_id": BARN, "user_id": MAKER})
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None, everything=everything)
    if everything:
        assert removed["swept"] == {teardown.MEMBERSHIPS: 1} and removed["left"] == {}
        assert mongo_db[teardown.MEMBERSHIPS].count_documents({}) == 0
    else:
        assert removed["swept"] == {} and removed["left"] == {teardown.MEMBERSHIPS: 1}
        assert [row["id"] for row in mongo_db[teardown.MEMBERSHIPS].find({})] == ["member_maker_untagged"]
        assert teardown.holds(mongo_db, BARN) == {}


def test_the_audit_rows_a_refresh_keeps_are_the_apps_own_record_of_a_barn_made_by_sign_up_and_of_a_plan_moved():
    from core import barn_plan

    assert kept.MADE_AUDIT == ("barn.created_by_signup", barn_plan.AUDIT_ACTION)
    route = (Path(__file__).resolve().parents[1] / "routes" / "barn_joining.py").read_text(encoding="utf-8")
    assert route.count(f'action="{kept.MADE_AUDIT[0]}"') == 1


def test_a_refresh_keeps_how_a_kept_barn_was_made_in_the_audit_trail_and_everything_removes_it_with_the_barn(
        mongo_db):
    """The audit rows of a kept barn's creation and of its plan's move onto it (the seed's run wrote them, so they
    carry the tag) stay with the barn; the barn's other tagged audit rows, and those of a barn that is not kept, go.
    ``everything`` removes them with the barn."""
    _made_barn(mongo_db)
    _the_rest(mongo_db)
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert sorted(row["id"] for row in mongo_db[teardown.AUDIT].find({})) == sorted(
        f"audit_{action}_{BARN}" for action in kept.MADE_AUDIT)
    teardown.teardown(mongo_db, delete_file=lambda key: None, everything=True)
    assert mongo_db[teardown.AUDIT].count_documents({}) == 0


def test_a_kept_barn_holds_nothing_after_a_refresh_but_what_is_kept_and_what_is_never_removed(mongo_db):
    _made_barn(mongo_db)
    _comp(mongo_db)
    _the_rest(mongo_db)
    mongo_db.tasks.insert_one({"id": "task_server", "barn_id": BARN})
    mongo_db.audit_log.insert_one({"id": "audit_capture", "barn_id": BARN})
    assert teardown.holds(mongo_db, BARN) == {"horses": 1, teardown.MEMBERSHIPS: 1, "tasks": 1, "users": 1}
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert teardown.holds(mongo_db, BARN) == {}
    # A row the sweep does not take, and a tagged row a refresh does not keep, are both held.
    mongo_db.pasture_notes.insert_one({"id": "note_server", "barn_id": BARN})
    mongo_db.horses.insert_one({"id": "horse_tagged", "barn_id": BARN, **TAG})
    assert teardown.holds(mongo_db, BARN) == {"horses": 1, "pasture_notes": 1}
    assert teardown.holds(mongo_db, "barn_lookalike") == {}


def test_an_outside_account_whose_own_barn_is_a_kept_barn_is_held_after_a_refresh(mongo_db):
    """An account from outside the sample that joined a kept barn keeps its account (no removal takes one), and its
    membership is swept. Its own barn (``users.barn_id``, where the app puts it when no other barn is named) is
    still the kept barn, so a run would fill the barn that account opens: the kept barn holds it. The barn maker's
    own account names the barn too, and is kept: it is never held."""
    _made_barn(mongo_db)
    mongo_db.users.insert_one({"id": "user_outside", "barn_id": BARN})
    mongo_db[teardown.MEMBERSHIPS].insert_one({"id": "member_outside", "barn_id": BARN, "user_id": "user_outside"})
    teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert mongo_db.users.count_documents({"id": "user_outside", "barn_id": BARN}) == 1, "no account changes"
    assert mongo_db[teardown.MEMBERSHIPS].count_documents({"id": "member_outside"}) == 0
    assert teardown.holds(mongo_db, BARN) == {"users": 1}
    mongo_db.users.update_one({"id": "user_outside"}, {"$set": {"barn_id": "barn_of_its_own"}})
    assert teardown.holds(mongo_db, BARN) == {}


# ---- a barn made and not recorded -----------------------------------------------------------------------------
#
# A run can stop after the app made a barn and before the seed recorded it: the creation's reply is lost, or the
# run is interrupted between the two. The app's own rows then say what happened (``core/barn_joining``): the
# maker's account moved into the barn (``users.workspace`` is ``barn`` and ``users.barn_id`` names it), and the
# barn's row names its creator (``barns.created_by``). Both are written in one transaction.

def _made_not_recorded(database, slot="first", maker=MAKER, barn=BARN):
    """A barn the app made for ``slot``'s maker, every row of it written, and the seed's record still without it."""
    kept.record_account(database, slot, maker)
    database.users.insert_one({"id": maker, "barn_id": barn, "workspace": kept.IN_A_BARN, **TAG})
    database.barns.insert_one({"id": barn, kept.CREATED_BY: maker, "subscription_tier_code": "a tier", **TAG})
    database[teardown.MEMBERSHIPS].insert_one({"id": f"member_{maker}", "barn_id": barn, "account_id": barn,
                                               "user_id": maker, **TAG})
    for name in kept.PLAN_ROWS:
        database[name].insert_one({"id": f"{name}_{barn}", "account_id": barn, **TAG})
    for action in kept.MADE_AUDIT:
        database[teardown.AUDIT].insert_one({"id": f"audit_{action}_{barn}", "action": action, "barn_id": barn, **TAG})


def test_the_rows_read_for_a_barn_made_and_not_recorded_are_the_apps_own_fields():
    from core import barn_joining

    assert kept.IN_A_BARN == barn_joining.WORKSPACE_BARN
    assert kept.IN_A_BARN != barn_joining.WORKSPACE_PRIVATE


def test_a_refresh_records_a_barn_made_and_not_recorded_and_keeps_it_with_its_membership_and_plan(mongo_db):
    _made_not_recorded(mongo_db)
    _comp(mongo_db)
    _the_rest(mongo_db)
    recorded = {"barns": [BARN], teardown.MEMBERSHIPS: [f"member_{MAKER}"],
                "account_subscriptions": [f"account_subscriptions_{BARN}"],
                "account_usage_limits": [f"account_usage_limits_{BARN}"],
                teardown.AUDIT: sorted(f"audit_{action}_{BARN}" for action in kept.MADE_AUDIT)}
    before = {name: [_clean(row) for row in mongo_db[name].find({**tags.TAG_FILTER, "id": {"$in": ids}}).sort("id")]
              for name, ids in recorded.items()}
    untagged = _untagged(mongo_db)
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", MAKER, BARN)}
    after = {name: [_clean(row) for row in mongo_db[name].find(tags.TAG_FILTER).sort("id")] for name in recorded}
    assert after == before, "the barn, the maker's membership, the plan's rows and how it was made, unchanged"
    assert {name: sorted(row["id"] for row in rows) for name, rows in after.items()} == recorded
    assert removed["rows"] == {"horses": 1, teardown.SESSIONS: 1, "notification_preferences": 1, "users": 1,
                               teardown.MEMBERSHIPS: 1, teardown.AUDIT: 2}
    assert _untagged(mongo_db) == untagged, "no untagged row is touched"
    # The record now names the barn: the next refresh keeps the same, as for any barn the seed recorded.
    again = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert again["rows"] == {} and again["kept"] == removed["kept"]


def test_a_dry_run_counts_a_barn_made_and_not_recorded_as_kept_and_records_nothing(mongo_db):
    _made_not_recorded(mongo_db)
    _the_rest(mongo_db)
    before = teardown.snapshot(mongo_db)
    would = teardown.teardown(mongo_db, dry_run=True)
    assert teardown.snapshot(mongo_db) == before
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", MAKER, None)}
    assert would["kept"]["barns"] == 1 and "barns" not in would["rows"]


def test_an_account_still_in_its_own_workspace_with_no_barn_is_kept_as_it_is(mongo_db):
    """A barn maker whose creation was refused (where payment comes before access) or never tried: nothing to
    record, and the refresh keeps the record and the account as before."""
    kept.record_account(mongo_db, "second", "user_waiting")
    mongo_db.users.insert_one({"id": "user_waiting", "barn_id": "acct_owner_waiting", "workspace": "private", **TAG})
    mongo_db.barns.insert_one({"id": "barn_of_someone_else", kept.CREATED_BY: "user_else", **TAG})
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert kept.makers(mongo_db) == {"second": kept.Maker("second", "user_waiting", None)}
    assert mongo_db.users.count_documents({"id": "user_waiting"}) == 1
    assert removed["rows"] == {"barns": 1}


def _another_barn_named_creator(database):
    database.barns.insert_one({"id": "barn_also", kept.CREATED_BY: MAKER, **TAG})


def _account_names_another_barn(database):
    database.users.update_one({"id": MAKER}, {"$set": {"barn_id": "barn_elsewhere"}})


def _barn_names_another_creator(database):
    database.barns.update_one({"id": BARN}, {"$set": {kept.CREATED_BY: "user_else"}})


def _account_in_its_own_workspace(database):
    database.users.update_one({"id": MAKER}, {"$set": {"workspace": "private", "barn_id": "acct_owner_maker"}})


def _barn_without_the_tag(database):
    database.barns.update_one({"id": BARN}, {"$unset": {field: "" for field in TAG}})


def _barn_gone(database):
    database.barns.delete_one({"id": BARN})


def _barn_recorded_for_the_other_slot(database):
    kept.record_account(database, "second", "user_second")
    kept.record_barn(database, "second", BARN)


def _account_gone(database):
    database.users.delete_one({"id": MAKER})


def _account_without_a_workspace(database):
    database.users.update_one({"id": MAKER}, {"$unset": {"workspace": ""}})


#: What the stop says where the account's row does not show it in a barn: it is in its own workspace, it has no
#: row, or its row names no workspace.
NOT_IN_A_BARN = "the account's row does not show it in a barn while a barn names it as its creator"
#: Each way the rows can disagree, with what the stop says disagrees and how many barns name the maker as creator.
AMBIGUOUS = {
    "a second tagged barn names the maker as its creator": (
        _another_barn_named_creator, "more than one barn names the account as its creator", 2),
    "the account names another barn than the one naming it as creator": (
        _account_names_another_barn, "the account names another barn than the one naming it as its creator", 1),
    "the barn the account names was created by another account": (
        _barn_names_another_creator, "the account is in a barn while no barn names it as its creator", 0),
    "the account is in its own workspace and a tagged barn names it as creator": (
        _account_in_its_own_workspace, NOT_IN_A_BARN, 1),
    "the account has no row and a tagged barn names it as creator": (_account_gone, NOT_IN_A_BARN, 1),
    "the account's row names no workspace and a tagged barn names it as creator": (
        _account_without_a_workspace, NOT_IN_A_BARN, 1),
    "the barn naming the maker as creator is not tagged": (
        _barn_without_the_tag, "the barn naming the account as its creator does not carry the tag", 1),
    "the account names a barn that has no row": (
        _barn_gone, "the account is in a barn while no barn names it as its creator", 0),
    "the barn is the other slot's recorded barn": (
        _barn_recorded_for_the_other_slot,
        "the barn naming the account as its creator is already kept as the second barn", 1),
}


@pytest.mark.parametrize("everything", [False, True], ids=["refresh", "everything"])
@pytest.mark.parametrize("change, what, count", list(AMBIGUOUS.values()), ids=list(AMBIGUOUS))
def test_where_the_rows_do_not_agree_which_barn_the_maker_made_a_refresh_stops_and_changes_nothing(
        mongo_db, change, what, count, everything):
    """Ambiguous evidence: a refresh (and its dry run) stops before anything is removed or written, and says which
    barn maker and what disagrees, never a value. ``everything`` asks for no barn to be kept, so it removes as
    always."""
    _made_not_recorded(mongo_db)
    _comp(mongo_db)
    _the_rest(mongo_db)
    change(mongo_db)
    before = teardown.snapshot(mongo_db)
    if everything:
        teardown.teardown(mongo_db, delete_file=lambda key: None, everything=True)
        assert teardown.count_tagged(mongo_db) == {}
        return
    for dry_run in (True, False):
        with pytest.raises(kept.Unverified) as stopped:
            teardown.teardown(mongo_db, delete_file=lambda key: None, dry_run=dry_run)
        assert teardown.snapshot(mongo_db) == before, "nothing is removed or written"
        assert (stopped.value.slot, stopped.value.what, stopped.value.count) == ("first", what, count)
        said = "\n".join(stopped.value.lines())
        assert "first" in said and "teardown --all" in said
        assert not any(value in said for value in (MAKER, BARN, "barn_also", "barn_elsewhere", "user_else",
                                                   "user_second", "acct_owner_maker"))


def test_a_refresh_records_no_barn_until_every_barn_maker_agrees(mongo_db):
    """The first barn maker's rows agree on the barn the app made and the second's do not: the refresh stops on the
    second, and the first's barn is not recorded either. Nothing is written part way."""
    _made_not_recorded(mongo_db)
    _made_not_recorded(mongo_db, "second", "user_second", "barn_second")
    mongo_db.barns.insert_one({"id": "barn_second_also", kept.CREATED_BY: "user_second", **TAG})
    before = teardown.snapshot(mongo_db)
    for dry_run in (True, False):
        with pytest.raises(kept.Unverified) as stopped:
            teardown.teardown(mongo_db, delete_file=lambda key: None, dry_run=dry_run)
        assert (stopped.value.slot, stopped.value.count) == ("second", 2)
        assert teardown.snapshot(mongo_db) == before, "nothing is removed or written"
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", MAKER, None),
                                     "second": kept.Maker("second", "user_second", None)}


def test_a_refresh_records_both_barns_where_both_barn_makers_agree(mongo_db):
    """Both barn makers' barns were made and neither recorded: the refresh records each against its own slot and
    keeps both."""
    _made_not_recorded(mongo_db)
    _made_not_recorded(mongo_db, "second", "user_second", "barn_second")
    removed = teardown.teardown(mongo_db, delete_file=lambda key: None)
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", MAKER, BARN),
                                     "second": kept.Maker("second", "user_second", "barn_second")}
    assert removed["rows"] == {} and removed["kept"]["barns"] == 2
    assert sorted(row["id"] for row in mongo_db.barns.find(tags.TAG_FILTER)) == sorted([BARN, "barn_second"])


def test_where_both_slots_record_one_account_a_refresh_stops_on_the_second_and_changes_nothing(mongo_db):
    """Both slots name the same account, and one barn names it as its creator: the first slot takes that barn, and
    the second stops on it, saying which slot keeps it."""
    _made_not_recorded(mongo_db)
    kept.record_account(mongo_db, "second", MAKER)
    before = teardown.snapshot(mongo_db)
    for dry_run in (True, False):
        with pytest.raises(kept.Unverified) as stopped:
            teardown.teardown(mongo_db, delete_file=lambda key: None, dry_run=dry_run)
        assert (stopped.value.slot, stopped.value.what, stopped.value.count) == (
            "second", "the barn naming the account as its creator is already kept as the first barn", 1)
        assert teardown.snapshot(mongo_db) == before, "nothing is removed or written"
