"""Every way the sample barn writes goes through one gate (``run.require_locks``): the environment's two locks,
then both asked again of the server that was reached. ``run.seed``, ``run.remove`` and ``run.check`` each stop at
it before a row is read or written, and before the app is asked for anything."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, locks, settings
from scripts.sample_barn import run as running

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"

#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))

LOCAL = {"APP_ENV": "development", "MONGO_URL": "mongodb://localhost:27017", "DB_NAME": "equinesync_local",
         locks.SECOND_SETTING: "equinesync_local", settings.PASSWORD_SETTING: "not-a-real-password",
         settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
REMOTE = {"APP_ENV": "staging", "MONGO_URL": "mongodb://member-00.example.net:27017,member-01.example.net:27017/",
          "DB_NAME": locks.STAGING_DATABASE, locks.SECOND_SETTING: locks.STAGING_DATABASE,
          settings.PASSWORD_SETTING: "not-a-real-password", settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}


class _Untouchable:
    """Stands where the app's client or a collection would: any use of it fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"used before the locks passed: {name}")

    def __getitem__(self, name):
        raise AssertionError(f"read before the locks passed: {name}")


def _database(name, names):
    """A database that answers only its name and the server's list of names. Anything else fails the test."""
    def listing():
        if isinstance(names, Exception):
            raise names
        return names

    class Database(_Untouchable):
        pass

    database = Database()
    object.__setattr__(database, "name", name)
    object.__setattr__(database, "client", SimpleNamespace(list_database_names=listing))
    return database


def _writers(env, database):
    cast = casting.load(FIXTURE)
    return {
        "seed": lambda: running.seed(_Untouchable(), database, env, cast, clock.anchor_now()),
        "remove": lambda: running.remove(database, env),
        "check": lambda: running.check(_Untouchable(), database, env, cast),
    }


WRITERS = ("seed", "remove", "check")

REFUSED_BY_THE_SERVER = {
    "the server holds a production database": (
        LOCAL, ["admin", "local", "equinesync_local", "equinesync_production"],
        "the server holds a production database"),
    "a member-host address reaches a server that holds production": (
        REMOTE, ["admin", "equinesync_production"], "the server holds a production database"),
    "the remote server does not hold the target yet": (
        REMOTE, ["admin", "local", "another_database"], "the target database does not exist on the remote server"),
    "the server will not say what it holds": (
        LOCAL, RuntimeError("not allowed to list databases"), "the server's database names could not be read"),
}


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("case", sorted(REFUSED_BY_THE_SERVER))
def test_the_server_refuses_before_anything_is_read_or_written(case, writer):
    env, names, reason = REFUSED_BY_THE_SERVER[case]
    with pytest.raises(locks.Refused) as refused:
        _writers(env, _database(env["DB_NAME"], names))[writer]()
    assert str(refused.value) == reason


@pytest.mark.parametrize("writer", WRITERS)
def test_the_environments_locks_still_come_first(writer):
    env = {**LOCAL, locks.SECOND_SETTING: ""}
    with pytest.raises(locks.Refused) as refused:
        _writers(env, _database(env["DB_NAME"], ["admin"]))[writer]()
    assert str(refused.value) == f"{locks.SECOND_SETTING} is not set"


@pytest.mark.parametrize("writer", WRITERS)
def test_another_database_than_the_one_the_locks_checked_is_refused(writer):
    with pytest.raises(locks.Refused) as refused:
        _writers(LOCAL, _database("some_other_database", ["admin", "equinesync_local"]))[writer]()
    assert str(refused.value) == "the connected database is not the one the locks checked"


def test_the_gate_passes_a_local_database_and_the_staging_database_that_exists():
    running.require_locks(LOCAL, _database(LOCAL["DB_NAME"], ["admin", "local"]))
    running.require_locks(REMOTE, _database(REMOTE["DB_NAME"], ["admin", locks.STAGING_DATABASE]))


def test_the_report_says_which_environment_name_the_run_was_given():
    assert "Ran with APP_ENV staging." in running.Report(version="v", anchor="2027-01-31", app_env="staging").lines()
    assert "Ran with APP_ENV not set." in running.Report(version="v", anchor="2027-01-31").lines()


def test_the_report_counts_the_untagged_rows_that_named_the_barn_it_removed_first():
    report = running.Report(version="v", anchor="2027-01-31", removed_first={"horses": 3},
                            left_first={"tasks": 2, "user_sessions": 1})
    lines = report.lines()
    at = lines.index("Removed the previous sample barn first: 3 rows.")
    assert lines[at + 1] == ("Rows without the tag that name the previous sample barn or one of its accounts, "
                             "stored by a running server and not removed: 3 in 2 collections.")
    assert lines[at + 2:at + 4] == ["  tasks: 2", "  user_sessions: 1"]
    assert not any("without the tag" in line for line in running.Report(version="v", anchor="2027-01-31").lines())


def test_the_report_says_what_a_refresh_swept_kept_and_left_of_a_plan_counts_only():
    report = running.Report(version="v", anchor="2027-01-31", removed_first={"horses": 3},
                            swept_first={"tasks": 2}, kept_first={"barns": 2, "users": 2},
                            plans_first={"subscriptions": 2})
    lines = report.lines()
    at = lines.index("Removed the previous sample barn first: 3 rows.")
    assert lines[at + 1].endswith("removed with it: 2 in 1 collections.") and lines[at + 2] == "  tasks: 2"
    assert lines[at + 3] == ("The barn makers' accounts and barns, kept for the next run (teardown --all removes "
                             "them): 4 rows in 2 collections.")
    assert lines[at + 4:at + 6] == ["  barns: 2", "  users: 2"]
    assert lines[at + 6] == ("Rows of a plan or a comp, without the tag, for the sample barns and accounts, left as "
                             "they are: 2 in 1 collections.")
    assert lines[at + 7] == "  subscriptions: 2"
    assert running.kept_lines({}) == [] and running.plans_lines({}, everything=True) == []
    # A dry run of teardown --all removes nothing: its plan rows would point at a barn and an account it would remove.
    would = running.plans_lines({"subscriptions": 2}, everything=True, would=True)
    assert "would point at a barn or an account teardown --all would remove" in would[0]
    assert "just removed" not in would[0] and "needs a new plan" in would[0] and would[1:] == ["  subscriptions: 2"]
    assert "would be kept" in running.kept_lines({"users": 1}, would=True)[0]


def test_a_run_that_stopped_at_the_barn_step_says_who_waits_by_slot_and_role_and_what_to_do():
    report = running.Report(version="v", anchor="2027-01-31",
                            waiting=[("first", "barn_owner"), ("second", "second_barn_manager")])
    lines = report.lines()
    at = next(index for index, line in enumerate(lines) if line.startswith(running.WAITING))
    assert lines[at].endswith("wait for a plan: 2. Nothing was written past the barn step.")
    assert lines[at + 1:at + 3] == ["  the first barn's maker: the cast's barn_owner",
                                    "  the second barn's maker: the cast's second_barn_manager"]
    assert lines[at + 3].startswith("Once a platform administrator has given each of them a plan, run the seed again")
    assert running.waiting_lines([]) == []
    assert not any(line.startswith(running.WAITING) for line in running.Report(version="v", anchor="a").lines())


# ---- settings that were retired ---------------------------------------------------------------------------

@pytest.mark.parametrize("setting", settings.RETIRED_SETTINGS)
@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("value", ["a value", ""], ids=["set", "set empty"])
def test_a_retired_setting_stops_every_writer_before_anything_is_written(writer, setting, value):
    """A setting the seed no longer reads would be ignored without a word: present at all, it stops the run before
    anything is written (the database here answers its name and the server's list, and nothing else), and the
    message names the setting, never its value."""
    env = {**LOCAL, setting: value}
    with pytest.raises(settings.RetiredSetting) as stopped:
        _writers(env, _database(LOCAL["DB_NAME"], ["admin", "local"]))[writer]()
    assert setting in str(stopped.value) and "retired" in str(stopped.value)
    assert stopped.value.names == [setting]
    if value:
        assert value not in str(stopped.value)


def test_without_a_retired_setting_nothing_is_stopped():
    settings.require_none_retired(LOCAL)
    assert not set(settings.RETIRED_SETTINGS) & set(LOCAL)


# ---- a kept barn that holds rows that are not the sample's ------------------------------------------------

def test_a_kept_barn_that_holds_a_row_the_sweep_does_not_take_stops_the_seed_before_anything_is_built(
        mongo_url, mongo_db):
    """The refresh the seed starts with keeps the barn makers' barns and sweeps them. A row it does not take (here
    in a collection outside the sweep) stops the run once the removal is done, naming the collection and the count:
    the app's client is never touched, so nothing is built and no sign-in is made."""
    from scripts.sample_barn import kept, tags

    kept.record_account(mongo_db, "first", "user-maker")
    kept.record_barn(mongo_db, "first", "barn-kept")
    mongo_db.users.insert_one({"id": "user-maker", "barn_id": "barn-kept", **tags.tag_fields()})
    mongo_db.barns.insert_one({"id": "barn-kept", **tags.tag_fields()})
    mongo_db.pasture_notes.insert_many([{"id": "note-a", "barn_id": "barn-kept"},
                                        {"id": "note-b", "barn_id": "barn-kept"}])
    mongo_db.tasks.insert_one({"id": "task-a", "barn_id": "barn-kept"})          # swept: not held
    mongo_db.horses.insert_one({"id": "horse-a", "barn_id": "barn-kept", **tags.tag_fields()})   # removed: not held
    with pytest.raises(running.KeptNotEmpty) as stopped:
        running.seed(_Untouchable(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now())
    assert stopped.value.held == {"first": {"pasture_notes": 2}}
    assert str(stopped.value) == "a kept barn holds rows that are not the sample's: the first barn: pasture_notes 2"
    assert mongo_db.pasture_notes.count_documents({}) == 2 and mongo_db.tasks.count_documents({}) == 0
    assert mongo_db.barns.count_documents({"id": "barn-kept"}) == 1 and mongo_db.users.count_documents({}) == 1
    # The removal was done before the stop: what it removed, swept and kept is said, as for any other stop.
    assert (stopped.value.removed, stopped.value.swept) == ({"horses": 1}, {"tasks": 1})
    assert stopped.value.kept == {"barns": 1, kept.COLLECTION: 1, "users": 1}
    lines = stopped.value.lines()
    assert lines[0] == f"Stopped before building anything: {stopped.value}."
    assert "The rest of the previous sample barn was removed first: 1 rows." in lines
    # What the barn holds comes first, by collection and count, then what the removal did.
    assert lines.index("What the first barn holds: 2 rows in 1 collections.") < lines.index(
        "The rest of the previous sample barn was removed first: 1 rows.")
    assert [line for line in lines if line.startswith("  ")] == [
        "  pasture_notes: 2", "  tasks: 1", "  barns: 1", f"  {kept.COLLECTION}: 1", "  users: 1", "  pasture_notes: 2"]
    advice = [line for line in lines if line.startswith("Under ")]
    assert len(advice) == 1 and advice[0].startswith("Under pasture_notes: ") and "teardown --all" in advice[0]
    assert not any("users" in line and "own barn" in line for line in lines), "no account is held here"


def test_an_account_from_outside_that_still_opens_a_kept_barn_stops_the_seed_and_says_what_to_do(mongo_url, mongo_db):
    """An account from outside the sample that joined a kept barn keeps its account through a refresh, and its own
    barn is still the kept barn: the run stops before anything is built, and says how to go on."""
    from scripts.sample_barn import kept, tags

    kept.record_account(mongo_db, "first", "user-maker")
    kept.record_barn(mongo_db, "first", "barn-kept")
    mongo_db.users.insert_many([{"id": "user-maker", "barn_id": "barn-kept", **tags.tag_fields()},
                                {"id": "user-outside", "barn_id": "barn-kept"}])
    mongo_db.barns.insert_one({"id": "barn-kept", **tags.tag_fields()})
    mongo_db.account_memberships.insert_one({"id": "member-outside", "barn_id": "barn-kept",
                                             "user_id": "user-outside"})
    with pytest.raises(running.KeptNotEmpty) as stopped:
        running.seed(_Untouchable(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now())
    assert stopped.value.held == {"first": {"users": 1}} and stopped.value.swept == {"account_memberships": 1}
    assert mongo_db.users.count_documents({"id": "user-outside", "barn_id": "barn-kept"}) == 1, "no account changes"
    lines = stopped.value.lines()
    assert "What the first barn holds: 1 rows in 1 collections." in lines and "  users: 1" in lines
    advice = [line for line in lines if line.startswith("Under ")]
    assert len(advice) == 1 and "own barn" in advice[0] and "teardown --all" in advice[0]


def test_a_kept_barn_that_holds_an_account_and_rows_of_other_collections_is_told_about_each(mongo_url, mongo_db):
    """Each barn a refresh kept is named with what it holds, by collection and count, and there is a word on what
    to do for an account and one for every other collection."""
    from scripts.sample_barn import kept, tags

    for slot, maker, barn in (("first", "user-maker", "barn-kept"), ("second", "user-maker-2", "barn-kept-2")):
        kept.record_account(mongo_db, slot, maker)
        kept.record_barn(mongo_db, slot, barn)
        mongo_db.users.insert_one({"id": maker, "barn_id": barn, **tags.tag_fields()})
        mongo_db.barns.insert_one({"id": barn, **tags.tag_fields()})
    mongo_db.users.insert_one({"id": "user-outside", "barn_id": "barn-kept"})
    mongo_db.pasture_notes.insert_one({"id": "note-a", "barn_id": "barn-kept-2"})
    mongo_db.feed_logs.insert_many([{"id": "feed-a", "barn_id": "barn-kept-2"},
                                    {"id": "feed-b", "barn_id": "barn-kept-2"}])
    with pytest.raises(running.KeptNotEmpty) as stopped:
        running.seed(_Untouchable(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now())
    assert stopped.value.held == {"first": {"users": 1}, "second": {"feed_logs": 2, "pasture_notes": 1}}
    lines = stopped.value.lines()
    first, second = (lines.index("What the first barn holds: 1 rows in 1 collections."),
                     lines.index("What the second barn holds: 3 rows in 2 collections."))
    assert lines[first + 1:second] == ["  users: 1"]
    assert lines[second + 1:second + 3] == ["  feed_logs: 2", "  pasture_notes: 1"]
    advice = [line for line in lines if line.startswith("Under ")]
    assert len(advice) == 2
    assert advice[0].startswith("Under users: ") and "own barn" in advice[0]
    assert advice[1].startswith("Under feed_logs, pasture_notes: ") and "teardown --all" in advice[1]


# ---- files of a barn that is being replaced ----------------------------------------------------------------

def _local(mongo_url, mongo_db):
    return {"APP_ENV": "test", "MONGO_URL": mongo_url, "DB_NAME": mongo_db.name, locks.SECOND_SETTING: mongo_db.name,
            settings.PASSWORD_SETTING: "not-a-real-password", settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}


def test_the_seed_does_not_build_on_files_it_could_not_remove(mongo_url, mongo_db):
    """A run removes the barn that was there first. A file it cannot remove keeps its row, so the run stops
    before the app is asked for anything: a new barn is never built on top of what is left."""
    from scripts.sample_barn import tags

    mongo_db.documents.insert_one({"id": "left", "storage_key": "sample/left.pdf", **tags.tag_fields()})
    cast = casting.load(FIXTURE)
    env = _local(mongo_url, mongo_db)

    def stuck(key):
        raise RuntimeError("the store said no")

    for delete_file in (None, stuck):
        with pytest.raises(running.NotRemoved) as stopped:
            running.seed(_Untouchable(), mongo_db, env, cast, clock.anchor_now(), delete_file=delete_file)
        assert stopped.value.files == 1 and "sample/left.pdf" not in str(stopped.value)
        assert mongo_db.documents.count_documents({"id": "left"}) == 1


def test_a_run_that_stops_on_a_file_says_how_many_untagged_rows_named_the_barn_it_removed(mongo_url, mongo_db):
    """The barn that was there is gone but for the row of the file, so no later run can tell which untagged rows
    were its. The stop itself carries the count, by collection, and nothing else of those rows."""
    from scripts.sample_barn import tags

    mongo_db.barns.insert_many([{"id": "barn-ours", **tags.tag_fields()}, {"id": "barn-theirs"}])
    mongo_db.users.insert_one({"id": "user-ours", **tags.tag_fields()})
    mongo_db.documents.insert_one({"id": "left", "storage_key": "sample/left.pdf", **tags.tag_fields()})
    # In a collection the sweep does not take, so they stay and are counted; and a task, which the sweep takes.
    mongo_db.pasture_notes.insert_many([{"id": "note-a", "barn_id": "barn-ours"},
                                        {"id": "note-b", "barn_id": "barn-ours"},
                                        {"id": "note-c", "barn_id": "barn-theirs"}])
    mongo_db.tasks.insert_one({"id": "task-a", "barn_id": "barn-ours"})
    mongo_db.user_sessions.insert_one({"id": "session-a", "user_id": "user-ours"})
    cast = casting.load(FIXTURE)
    env = _local(mongo_url, mongo_db)

    with pytest.raises(running.NotRemoved) as stopped:
        running.seed(_Untouchable(), mongo_db, env, cast, clock.anchor_now())
    assert stopped.value.files == 1 and stopped.value.left == {"pasture_notes": 2, "user_sessions": 1}
    assert stopped.value.removed == {"barns": 1, "users": 1}, "the rest of that barn was removed first"
    assert stopped.value.swept == {"tasks": 1}
    assert "note-" not in str(stopped.value) and "barn-ours" not in str(stopped.value)
    assert mongo_db.barns.count_documents({"id": "barn-ours"}) == 0 and mongo_db.pasture_notes.count_documents({}) == 3

    # The barn's own rows are gone: the next run still stops on the file, and has nothing left to count.
    with pytest.raises(running.NotRemoved) as again:
        running.seed(_Untouchable(), mongo_db, env, cast, clock.anchor_now())
    assert again.value.files == 1 and again.value.left == {} and again.value.removed == {}
    stopped = running.NotRemoved(2)
    assert stopped.left == {} and stopped.removed == {} and stopped.swept == {}


def test_the_seed_removes_the_files_of_the_barn_it_replaces(mongo_url, mongo_db):
    from scripts.sample_barn import tags

    mongo_db.documents.insert_many([{"id": "ours", "storage_key": "sample/ours.pdf", **tags.tag_fields()},
                                    {"id": "theirs", "storage_key": "theirs/kept.pdf"}])
    removed = []

    class Stop(Exception):
        pass

    class Client:
        """Stands where the app's client would: the first use of it ends the test's run."""
        def __getattr__(self, name):
            raise Stop()

    with pytest.raises(Stop):
        running.seed(Client(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now(),
                     delete_file=removed.append)
    assert removed == ["sample/ours.pdf"]
    assert [row["id"] for row in mongo_db.documents.find({})] == ["theirs"]


def test_the_old_barns_files_are_removed_before_the_guard_on_sending_goes_up(mongo_url, mongo_db, monkeypatch):
    """A real file store is reached over the network, which the guard on sending refuses. The removal comes
    first, so the store is reached; the request below would be refused inside the guard and the file kept."""
    import http.client

    from scripts.sample_barn import tags

    asked = []
    monkeypatch.setattr(http.client.HTTPConnection, "request",
                        lambda self, method, url, *args, **kwargs: asked.append((method, url)))
    mongo_db.documents.insert_one({"id": "ours", "storage_key": "sample/ours.pdf", **tags.tag_fields()})

    def over_the_network(key):
        http.client.HTTPConnection("store.invalid").request("DELETE", "/" + key)

    class Stop(Exception):
        pass

    class Client:
        """Stands where the app's client would: the first use of it ends the test's run."""
        def __getattr__(self, name):
            raise Stop()

    with pytest.raises(Stop):
        running.seed(Client(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now(),
                     delete_file=over_the_network)
    assert asked == [("DELETE", "/sample/ours.pdf")]
    assert mongo_db.documents.count_documents({}) == 0


@pytest.mark.parametrize("named", [None, "r2"], ids=["no store named", "a store named without its settings"])
def test_the_apps_stand_in_store_is_not_a_way_to_remove_a_file(named, mongo_db, monkeypatch):
    """With no store named, or one named incompletely, the app falls back to a stand-in whose delete removes
    nothing. Counting that as a removal would take the row and leave the file, so it is refused: the file is
    counted as not removed and its row is kept."""
    import storage

    from scripts.sample_barn import tags, teardown

    for name in ("STORAGE_PROVIDER", "STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY",
                 "STORAGE_BUCKET", "STORAGE_PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    if named:
        monkeypatch.setenv("STORAGE_PROVIDER", named)
    monkeypatch.setattr(storage, "_provider", None)
    assert isinstance(storage.get_provider(), storage.LocalDevStorage)

    remove = running.app_file_remover()
    with pytest.raises(running.NoFileStore):
        remove("sample/one.pdf")
    mongo_db.documents.insert_one({"id": "ours", "storage_key": "sample/ours.pdf", **tags.tag_fields()})
    removed = teardown.teardown(mongo_db, delete_file=remove)
    assert removed == {"rows": {}, "swept": {}, "kept": {}, "files": 0, "files_failed": 1, "left": {}, "plans": {}}
    assert mongo_db.documents.count_documents({"id": "ours"}) == 1


def test_the_way_to_remove_a_file_is_the_apps_own_store(monkeypatch):
    import storage

    asked = []

    class Store:
        async def delete(self, key):
            asked.append(key)

    monkeypatch.setattr(storage, "get_provider", lambda: Store())
    remove = running.app_file_remover()
    assert asked == [], "the store is not asked for until there is a file to remove"
    remove("sample/one.pdf")
    assert asked == ["sample/one.pdf"]


# ---- the cast's addresses, judged again before the first write ---------------------------------------------

@pytest.mark.parametrize("writer", ["seed", "check"])
@pytest.mark.parametrize("domains", [None, "other.example.net"], ids=["no domain named", "another domain named"])
def test_a_run_judges_the_casts_addresses_after_the_locks_and_before_anything_else(writer, domains):
    """Whatever built the cast, the run itself judges its addresses: past the locks, before the database or the
    app is asked for anything. The problem names the setting, never an address."""
    env = {key: value for key, value in LOCAL.items() if key != settings.ADDRESS_DOMAINS_SETTING}
    if domains is not None:
        env[settings.ADDRESS_DOMAINS_SETTING] = domains
    database = _database("equinesync_local", ["admin", "local", "equinesync_local"])
    with pytest.raises(casting.CastError) as stopped:
        _writers(env, database)[writer]()                    # the cast read without the settings: its shape alone
    assert all(settings.ADDRESS_DOMAINS_SETTING in problem for problem in stopped.value.problems)
    assert "@" not in str(stopped.value) and FIXTURE_DOMAINS not in str(stopped.value)


# ---- a run that stops part way says what it wrote to rows it did not make ---------------------------------

def test_a_run_that_stops_part_way_carries_its_writes_to_rows_it_did_not_make(mongo_url, mongo_db, monkeypatch):
    """The teardown cannot undo a write to a row the seed did not make. A finished run's report counts them; a run
    that stops part way carries the same count, by collection, on the error it stops with."""
    import asyncio

    from motor.motor_asyncio import AsyncIOMotorClient

    from scripts.sample_barn.driver import StepFailed

    mongo_db.tasks.insert_one({"id": "theirs", "title": "kept"})

    def write_as_the_app_does(title):
        """A write through Motor, as the app's routes make one (the tagging watches Motor's own methods)."""
        async def write():
            client = AsyncIOMotorClient(mongo_url)
            try:
                await client[mongo_db.name].tasks.update_one({"id": "theirs"}, {"$set": {"title": title}})
            finally:
                client.close()
        asyncio.run(write())

    class Writes:
        NAME, ROWS, SWITCHES, NEEDS, PARTS = "writes", (), (), (), ()

        @staticmethod
        def build(run):
            write_as_the_app_does("changed")
            raise StepFailed("POST", "/somewhere", 409, "refused")

    class Breaks(Writes):
        @staticmethod
        def build(run):
            write_as_the_app_does("changed again")
            raise KeyError("a-name-that-is-never-printed")

    for pack, error in ((Writes, StepFailed), (Breaks, KeyError)):
        monkeypatch.setattr(running.packs, "all_packs", lambda pack=pack: (pack,))
        with pytest.raises(error) as stopped:
            running.seed(_Untouchable(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE),
                         clock.anchor_now())
        assert stopped.value.foreign == {"tasks": 1}
        assert running.foreign_lines(stopped.value.foreign) == [
            "Rows the seed did not make were written to (the teardown cannot undo these): tasks x1."]
    assert mongo_db.tasks.find_one({"id": "theirs"})["title"] == "changed again", "both writes reached the row"
    assert running.foreign_lines({}) == [] and running.foreign_lines(None) == []


# ---- a message does not wait for the seed's own hold on its notice ----------------------------------------

def test_the_seed_builds_without_waiting_for_its_own_claims_and_puts_the_wait_back(mongo_url, mongo_db, monkeypatch):
    """Each message would otherwise wait out the app's whole ``DISPATCH_WAIT_SECONDS`` for a notice the seed itself
    holds. The wait is put back however the run ends."""
    import notifications

    wait, seen = notifications.DISPATCH_WAIT_SECONDS, []
    assert wait > 0

    class Stop(Exception):
        pass

    class Looks:
        NAME, ROWS, SWITCHES, NEEDS, PARTS = "looks", (), (), (), ()

        @staticmethod
        def build(run):
            seen.append(notifications.DISPATCH_WAIT_SECONDS)
            raise Stop()

    monkeypatch.setattr(running.packs, "all_packs", lambda: (Looks,))
    with pytest.raises(Stop):
        running.seed(_Untouchable(), mongo_db, _local(mongo_url, mongo_db), casting.load(FIXTURE), clock.anchor_now())
    assert seen == [0]
    assert notifications.DISPATCH_WAIT_SECONDS == wait
