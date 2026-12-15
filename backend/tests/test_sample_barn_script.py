"""``scripts/seed_sample_barn.py`` stops before it loads the app, opens a connection or writes anything when a
lock refuses, the cast is missing or wrong, or a password is missing. What it prints names a setting or a place in
the cast file, never a value.

Each case runs the script in a process of its own, so "the app was not loaded" is a fact about that process.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import List

import pytest

from scripts.sample_barn import clock, locks, screens, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.packs import all_packs, intake, orders

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = BACKEND / "tests" / "fixtures" / "sample_barn_cast.json"

#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]

# Runs the script's main(), then says which of the app's modules the process ended up holding and how many
# database clients it made.
PROBE = """
import json, sys
sys.path.insert(0, {backend!r})
import pymongo
clients = []
make = pymongo.MongoClient.__init__
def counted(self, *args, **kwargs):
    clients.append(1)
    return make(self, *args, **kwargs)
pymongo.MongoClient.__init__ = counted
{pin}
from scripts import seed_sample_barn
code = seed_sample_barn.main({argv!r})
held = sorted(name for name in ("server", "core.db", "motor", "mailer", "notifications") if name in sys.modules)
print("PROBE " + json.dumps({{"code": code, "loaded": held + ["a database client"] * len(clients)}}))
"""


@pytest.fixture
def run_script(mongo_url, mongo_db):
    """Run the script against the test's own (empty) database. Returns (exit code, modules loaded, output). With
    ``anchor``, the process takes that day for today at the barn; the app's own clock is not touched."""
    def run(argv, *, anchor=None, **changes):
        env = {
            "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
            "APP_ENV": "test", "MONGO_URL": mongo_url, "DB_NAME": mongo_db.name,
            locks.SECOND_SETTING: mongo_db.name, settings.PASSWORD_SETTING: PASSWORD,
            settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS,
            "JWT_SECRET": "test-only-secret-for-the-sample-barn-script",
            # Set, so a developer's own settings file cannot supply them.
            "STRIPE_API_KEY": "", "RESEND_API_KEY": "",
        }
        env.update(changes)
        pin = "" if anchor is None else (
            "from datetime import date\nfrom scripts.sample_barn import clock\n"
            f"clock.anchor_now = lambda: clock.Anchor(date.fromisoformat({anchor.isoformat()!r}))")
        done = subprocess.run([sys.executable, "-c", PROBE.format(backend=str(BACKEND), argv=list(argv), pin=pin)],
                              env=env, capture_output=True, text=True, timeout=300, cwd=str(BACKEND.parent))
        output = done.stdout + done.stderr
        probe = [line for line in done.stdout.splitlines() if line.startswith("PROBE ")]
        assert probe, output
        result = json.loads(probe[-1][len("PROBE "):])
        return result["code"], result["loaded"], output.replace(probe[-1], "")
    return run


def _reads_checked(output: str) -> int:
    """The number of reads a check says it made."""
    found = re.findall(r"^Checked (\d+) reads behind rows ", output, re.MULTILINE)
    assert len(found) == 1, output[-2000:]
    return int(found[0])


def _nothing_written(mongo_db):
    return mongo_db.list_collection_names() == []


REFUSED_BY_A_LOCK = {
    "production environment": ({"APP_ENV": "production"}, "APP_ENV names production"),
    "second setting absent": ({locks.SECOND_SETTING: ""}, f"{locks.SECOND_SETTING} is not set"),
    "second setting names another database": (
        {locks.SECOND_SETTING: "another_database"}, f"{locks.SECOND_SETTING} does not name the same database"),
    "live payment key": ({"STRIPE_API_KEY": "sk_live_not_a_real_key"}, "STRIPE_API_KEY is a live key"),
}


@pytest.mark.parametrize("command", [["seed", "--cast", str(FIXTURE)], ["check", "--cast", str(FIXTURE)],
                                     ["teardown"], ["teardown", "--all"], ["teardown", "--dry-run"], ["status"]],
                         ids=["seed", "check", "teardown", "teardown-all", "teardown-dry-run", "status"])
@pytest.mark.parametrize("case", sorted(REFUSED_BY_A_LOCK))
def test_a_lock_refuses_every_command_before_anything_is_loaded(run_script, mongo_db, command, case):
    changes, reason = REFUSED_BY_A_LOCK[case]
    code, loaded, output = run_script(command, **changes)
    assert code == 2
    assert loaded == [], "refused before the app or the database driver was loaded"
    assert f"Refused: {reason}" in output and "Nothing was read or written." in output
    assert _nothing_written(mongo_db)
    for value in changes.values():
        assert not value or value not in output or value == "production"
    assert PASSWORD not in output and "mongodb://" not in output


def test_without_a_cast_file_the_seed_stops_before_writing(run_script, mongo_db):
    code, loaded, output = run_script(["seed"])
    assert code == 2 and loaded == []
    assert "Stopped before writing anything." in output and "no cast file was named" in output
    assert _nothing_written(mongo_db)


def test_a_wrong_cast_stops_the_seed_and_names_the_place_not_the_value(run_script, mongo_db, tmp_path):
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    sheet["people"][2]["role"] = "a-role-nobody-knows"
    sheet["horses"][0]["owner"] = "a-key-nobody-has"
    wrong = tmp_path / "cast.json"
    wrong.write_text(json.dumps(sheet), encoding="utf-8")

    code, loaded, output = run_script(["seed", "--cast", str(wrong)])
    assert code == 2 and loaded == []
    assert "people[2].role is not a role the seed knows" in output
    assert "horses[0].owner does not name a person" in output
    assert "a-role-nobody-knows" not in output and "a-key-nobody-has" not in output
    for row in sheet["people"]:
        assert row["display_name"] not in output and row.get("email", "no-address") not in output
    assert _nothing_written(mongo_db)


@pytest.mark.parametrize("command", ["seed", "check"])
def test_a_part_a_pack_needs_and_the_file_lacks_stops_the_script_before_anything_is_loaded(run_script, mongo_db,
                                                                                         tmp_path, command):
    """The file leaves a part out by giving it the value null. A part that is simply not there stops the run
    before the app is loaded or the database is reached, and the part is named."""
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    part = sorted(sheet["parts"])[0]
    del sheet["parts"][part]
    lacking = tmp_path / "cast.json"
    lacking.write_text(json.dumps(sheet), encoding="utf-8")

    code, loaded, output = run_script([command, "--cast", str(lacking)])
    assert code == 2 and loaded == []
    assert f"parts.{part} is missing" in output and "give it the value null" in output
    for row in sheet["horses"]:
        assert row["name"] not in output
    assert _nothing_written(mongo_db)


@pytest.mark.parametrize("value, problem", [("", "is not set"), ("short", "is shorter than the app accepts")],
                         ids=["absent", "too-short"])
def test_without_a_usable_password_the_seed_stops_before_writing(run_script, mongo_db, value, problem):
    code, loaded, output = run_script(["seed", "--cast", str(FIXTURE)], **{settings.PASSWORD_SETTING: value})
    assert code == 2 and loaded == []
    assert f"Stopped before writing anything: {settings.PASSWORD_SETTING} {problem}." in output
    assert not value or value not in output.replace("shorter", "")
    assert _nothing_written(mongo_db)


def test_the_script_has_no_option_that_weakens_a_lock(run_script):
    for option in ("--allow-prod", "--force", "--production", "--yes"):
        done = subprocess.run([sys.executable, str(BACKEND / "scripts" / "seed_sample_barn.py"), "seed", option],
                              capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ.get("PATH", ""), "APP_ENV": "production"})
        assert done.returncode == 2 and "unrecognized arguments" in done.stderr, option


def test_status_and_teardown_report_counts_only(run_script, mongo_db):
    mongo_db.horses.insert_many([{"id": "ours", "sample_barn": True, "name": "a-name-that-is-never-printed"},
                                 {"id": "theirs", "name": "kept"}])
    code, _, output = run_script(["status"])
    assert code == 0 and "Tagged rows: 1 in 1 collections." in output and "horses: 1" in output

    code, _, output = run_script(["teardown", "--dry-run"])
    assert code == 0 and "Would remove 1 rows in 1 collections and 0 files." in output
    assert mongo_db.horses.count_documents({}) == 2

    code, _, output = run_script(["teardown"])
    assert code == 0 and "Removed 1 rows in 1 collections and 0 files." in output
    assert [row["id"] for row in mongo_db.horses.find({})] == ["theirs"]
    assert "a-name-that-is-never-printed" not in output and PASSWORD not in output and "mongodb://" not in output
    assert "without the tag" not in output, "no sample barn or account was there for a row to name"


def test_status_and_teardown_count_the_rows_a_running_server_stored_for_the_sample_barn(run_script, mongo_db):
    """Rows with no tag that name a sample barn (``barn_id``) or a sample account (``user_id``). Those in a
    collection the sweep names (``tasks`` here) go with the barn: ``status`` and the dry run say they would, the
    removal takes them. The rest are counted by collection and never removed. Nothing of theirs but the count is
    printed, and a row that names another barn stays."""
    mongo_db.barns.insert_many([{"id": "barn-ours", "sample_barn": True}, {"id": "barn-theirs"}])
    mongo_db.users.insert_many([{"id": "user-ours", "sample_barn": True}, {"id": "user-theirs"}])
    mongo_db.tasks.insert_many([{"id": "task-a", "barn_id": "barn-ours", "title": "text-that-is-never-printed"},
                                {"id": "task-b", "barn_id": "barn-ours"},
                                {"id": "task-c", "barn_id": "barn-theirs"}])
    mongo_db.user_sessions.insert_many([{"id": "session-a", "user_id": "user-ours"},
                                        {"id": "session-b", "user_id": "user-theirs"}])
    swept = ("Rows without the tag stored by a running server for the sample barn or one of its accounts, {verb} "
             "with it: 2 in 1 collections.")
    said = "Rows without the tag that name the sample barn or one of its accounts, stored by a running server and "
    said += "not removed: 1 in 1 collections."
    sessions = sorted(row["id"] for row in mongo_db.user_sessions.find({}))

    for command, first_line, verb, tasks in (
            (["status"], "Tagged rows: 2 in 2 collections.", "would be removed", ["task-a", "task-b", "task-c"]),
            (["teardown", "--dry-run"], "Would remove 2 rows in 2 collections and 0 files.", "would be removed",
             ["task-a", "task-b", "task-c"]),
            (["teardown"], "Removed 2 rows in 2 collections and 0 files.", "removed", ["task-c"])):
        code, _, output = run_script(command)
        assert code == 0 and first_line in output and said in output, command
        assert swept.format(verb=verb) in output, command
        assert "  tasks: 2" in output and "  user_sessions: 1" in output
        for never in ("task-a", "task-b", "session-a", "barn-ours", "user-ours", "text-that-is-never-printed"):
            assert never not in output, command
        assert sorted(row["id"] for row in mongo_db.tasks.find({})) == tasks, command
        assert sorted(row["id"] for row in mongo_db.user_sessions.find({})) == sessions, command
        assert "kept for the next run" not in output and "Rows of a plan or a comp" not in output

    assert sorted(row["id"] for row in mongo_db.barns.find({})) == ["barn-theirs"]
    code, _, output = run_script(["status"])
    assert code == 0 and "Tagged rows: 0 in 0 collections." in output and "without the tag" not in output


def test_a_seed_that_stops_on_a_file_it_cannot_remove_prints_the_count_of_rows_a_server_stored(run_script, mongo_db):
    """This shell names no file store, so the file of the barn that was there cannot be removed: its row is
    kept and the seed stops before building. The rest of that barn is gone by then, so the stop is the only
    place that can say how many untagged rows named it: those the sweep took with it, and those left. Counts
    only."""
    from scripts import seed_sample_barn

    mongo_db.barns.insert_many([{"id": "barn-ours", "sample_barn": True}, {"id": "barn-theirs"}])
    mongo_db.users.insert_one({"id": "user-ours", "sample_barn": True})
    mongo_db.documents.insert_one({"id": "doc-stuck", "storage_key": "sample/stuck.pdf", "sample_barn": True})
    mongo_db.tasks.insert_many([{"id": "task-a", "barn_id": "barn-ours", "title": "text-that-is-never-printed"},
                                {"id": "task-b", "barn_id": "barn-ours"},
                                {"id": "task-c", "barn_id": "barn-theirs"}])
    mongo_db.user_sessions.insert_one({"id": "session-a", "user_id": "user-ours"})

    code, _, output = run_script(["seed", "--cast", str(FIXTURE)])
    assert code == seed_sample_barn.FAILED
    assert ("Stopped before building anything: 1 files of the sample barn that was there could not be removed; "
            "their rows were kept.") in output
    assert "The rest of the previous sample barn was removed first: 2 rows." in output
    assert ("Rows without the tag stored by a running server for the previous sample barn or one of its accounts, "
            "removed with it: 2 in 1 collections.") in output
    assert ("Rows without the tag that name the previous sample barn or one of its accounts, stored by a running "
            "server and not removed: 1 in 1 collections.") in output
    assert "  tasks: 2" in output and "  user_sessions: 1" in output
    for never in ("task-a", "task-b", "session-a", "barn-ours", "user-ours", "doc-stuck", "sample/",
                  "text-that-is-never-printed", PASSWORD):
        assert never not in output
    assert sorted(row["id"] for row in mongo_db.barns.find({})) == ["barn-theirs"]
    assert mongo_db.documents.count_documents({"id": "doc-stuck"}) == 1
    assert [row["id"] for row in mongo_db.tasks.find({})] == ["task-c"]
    assert mongo_db.user_sessions.count_documents({}) == 1
    assert mongo_db.horses.count_documents({}) == 0, "nothing was built"

    code, _, output = run_script(["seed", "--cast", str(FIXTURE)])
    assert code == seed_sample_barn.FAILED and "Stopped before building anything: 1 files" in output
    assert "The rest of the previous sample barn was removed first: 0 rows." in output
    assert "without the tag" not in output, "the barn those rows named is gone: nothing is left to count them by"


def test_a_refusal_by_the_server_says_nothing_was_written(monkeypatch, capsys, mongo_db):
    """Past the environment's locks the server has been asked which databases it holds, so the script no longer
    says nothing was read. The reason is the lock's own words."""
    from scripts import seed_sample_barn

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    monkeypatch.setenv(locks.SECOND_SETTING, mongo_db.name)
    monkeypatch.setenv(settings.PASSWORD_SETTING, PASSWORD)
    monkeypatch.setenv(settings.ADDRESS_DOMAINS_SETTING, FIXTURE_DOMAINS)
    monkeypatch.setenv("STRIPE_API_KEY", "")
    locks.require_unlocked(os.environ)                   # the environment's locks pass: the refusal is the server's

    def refused(env):
        raise locks.Refused("the server holds a production database")
    monkeypatch.setattr(seed_sample_barn, "_database", refused)
    for command in (["seed", "--cast", str(FIXTURE)], ["check", "--cast", str(FIXTURE)], ["teardown"], ["status"]):
        assert seed_sample_barn.main(command) == seed_sample_barn.REFUSED
        printed = capsys.readouterr().out
        assert "Refused: the server holds a production database. Nothing was written." in printed
        assert "Nothing was read or written." not in printed and PASSWORD not in printed
    assert _nothing_written(mongo_db)


def test_a_seed_without_the_address_domains_stops_before_writing_and_names_the_setting(run_script, mongo_db):
    """The fixture holds addresses. With no domain named for them the seed stops before its first write, and
    what it prints names the setting and the places, never an address."""
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    addresses = [row["email"] for row in sheet["people"] if row.get("email")]
    assert addresses, "the fixture holds addresses"
    for command in (["seed", "--cast", str(FIXTURE)], ["check", "--cast", str(FIXTURE)]):
        code, loaded, output = run_script(command, **{settings.ADDRESS_DOMAINS_SETTING: ""})
        assert code == 2 and loaded == []
        assert "Stopped before writing anything. The cast file:" in output
        assert f"{settings.ADDRESS_DOMAINS_SETTING} is not set, and the cast holds addresses:" in output
        assert "people[0].email" in output
        assert "@" not in output and not any(address in output for address in addresses)
        assert PASSWORD not in output
    assert _nothing_written(mongo_db)


def _stops_part_way(monkeypatch, mongo_db, stop):
    from scripts import seed_sample_barn

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    monkeypatch.setenv(locks.SECOND_SETTING, mongo_db.name)
    monkeypatch.setenv(settings.PASSWORD_SETTING, PASSWORD)
    monkeypatch.setenv(settings.ADDRESS_DOMAINS_SETTING, FIXTURE_DOMAINS)
    monkeypatch.setenv("STRIPE_API_KEY", "")

    def stops(env, cast_path):
        raise stop
    monkeypatch.setattr(seed_sample_barn, "_seed", stops)
    return seed_sample_barn.main(["seed", "--cast", str(FIXTURE)])


def test_a_seed_that_stops_part_way_prints_its_writes_to_rows_it_did_not_make(monkeypatch, capsys, mongo_db):
    """``run.seed`` puts the count of the run's writes to rows it did not make on the stop; the script prints
    it there, by collection, counts only."""
    from scripts import seed_sample_barn
    from scripts.sample_barn.driver import StepFailed

    stop = StepFailed("POST", "/api/tasks", 422, "a-code")
    stop.foreign = {"tasks": 2, "horses": 1}
    assert _stops_part_way(monkeypatch, mongo_db, stop) == seed_sample_barn.FAILED
    printed = capsys.readouterr().out
    assert "Stopped part way: POST /api/tasks answered 422 (a-code)." in printed
    assert ("Rows the seed did not make were written to (the teardown cannot undo these): horses x1, tasks x2."
            in printed)

    stop = StepFailed("POST", "/api/tasks", 422, "")
    assert _stops_part_way(monkeypatch, mongo_db, stop) == seed_sample_barn.FAILED
    printed = capsys.readouterr().out
    assert "Stopped part way" in printed and "Rows the seed did not make" not in printed, "no writes, no line"


def test_an_error_nobody_expected_prints_the_writes_to_rows_the_seed_did_not_make(monkeypatch, capsys, mongo_db):
    from scripts import seed_sample_barn

    stop = KeyError("a-name-that-is-never-printed")
    stop.foreign = {"tasks": 1}
    assert _stops_part_way(monkeypatch, mongo_db, stop) == seed_sample_barn.FAILED
    printed = capsys.readouterr().out
    assert "Stopped on an error the seed did not expect: KeyError" in printed
    assert "Rows the seed did not make were written to (the teardown cannot undo these): tasks x1." in printed
    assert "never-printed" not in printed


def test_the_scripts_teardown_removes_the_files_tagged_rows_name_through_the_apps_own_store(
        monkeypatch, capsys, mongo_db):
    """A file is removed before its row. One the store will not remove keeps its row, the script says how many
    and exits failed, and the next teardown finds it again. A file an untagged row names is never touched, and
    no key is printed."""
    import storage

    from scripts import seed_sample_barn
    from scripts.sample_barn import tags

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    monkeypatch.setenv(locks.SECOND_SETTING, mongo_db.name)
    monkeypatch.setenv("STRIPE_API_KEY", "")
    removed, refuses = [], ["sample/stuck.pdf"]

    class Store:
        async def delete(self, key):
            if key in refuses:
                raise RuntimeError(f"the store said no about {key}")
            removed.append(key)

    monkeypatch.setattr(storage, "get_provider", lambda: Store())
    mongo_db.documents.insert_many([
        {"id": "ours", "storage_key": "sample/ours.pdf", **tags.tag_fields()},
        {"id": "stuck", "document_key": "sample/stuck.pdf", **tags.tag_fields()},
        {"id": "theirs", "storage_key": "theirs/kept.pdf"}])

    assert seed_sample_barn.main(["teardown", "--dry-run"]) == 0
    assert removed == [] and mongo_db.documents.count_documents({}) == 3
    capsys.readouterr()

    assert seed_sample_barn.main(["teardown"]) == seed_sample_barn.FAILED
    printed = capsys.readouterr().out
    assert "1 files could not be removed; their rows were kept." in printed
    assert removed == ["sample/ours.pdf"]
    assert sorted(row["id"] for row in mongo_db.documents.find({})) == ["stuck", "theirs"]
    assert "sample/" not in printed and "theirs/" not in printed

    refuses.clear()
    assert seed_sample_barn.main(["teardown"]) == 0
    assert removed == ["sample/ours.pdf", "sample/stuck.pdf"]
    assert [row["id"] for row in mongo_db.documents.find({})] == ["theirs"]


UNEXPECTED = {
    "a key that is a person's": KeyError("a-name-that-is-never-printed"),
    "a connection that names its host": RuntimeError("could not reach never-printed.example.net:27017 as a-name-that-is-never-printed"),
    "a setting the app refuses": ValueError("JWT_SECRET a-name-that-is-never-printed is too short"),
}


@pytest.mark.parametrize("case", sorted(UNEXPECTED))
def test_an_error_nobody_expected_is_reported_by_its_kind_and_place_never_its_words(monkeypatch, capsys, mongo_db, case):
    """What an error says can hold a name from the cast, a host or a setting's value. The script prints what kind
    of error it was and where in the seed it was raised, says what to do next, and never prints the error's own
    words or a traceback."""
    from scripts import seed_sample_barn

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    monkeypatch.setenv(locks.SECOND_SETTING, mongo_db.name)
    monkeypatch.setenv(settings.PASSWORD_SETTING, PASSWORD)
    monkeypatch.setenv(settings.ADDRESS_DOMAINS_SETTING, FIXTURE_DOMAINS)
    monkeypatch.setenv("STRIPE_API_KEY", "")
    locks.require_unlocked(os.environ)

    def breaks(env):
        raise UNEXPECTED[case]
    monkeypatch.setattr(seed_sample_barn, "_database", breaks)
    for command in (["seed", "--cast", str(FIXTURE)], ["check", "--cast", str(FIXTURE)], ["teardown"], ["status"]):
        assert seed_sample_barn.main(command) == seed_sample_barn.FAILED
        printed = capsys.readouterr()
        output = printed.out + printed.err
        assert f"Stopped on an error the seed did not expect: {type(UNEXPECTED[case]).__name__}" in output
        assert "test_sample_barn_script.py" in output and "in breaks" in output, "where it was raised"
        assert "run the teardown" in output
        assert "never-printed" not in output and "Traceback" not in output and PASSWORD not in output
        assert str(BACKEND.parent) not in output, "a place in the seed, not a path on this machine"
    assert _nothing_written(mongo_db)


def _makers(sheet) -> List[str]:
    """The cast keys of the two barn makers, in the order the barns are made, read from the cast's own rows."""
    return [row["key"] for role in ("barn_owner", "second_barn_manager") for row in sheet["people"]
            if row["role"] == role]


def test_on_a_target_that_asks_for_payment_first_the_script_stops_at_the_barns_and_names_who_waits(
        run_script, mongo_db):
    """Payment before access for barn owners (the app's gate roles setting). Each barn maker signs up and is
    refused at the barn's creation with the app's ``payment_required``; the seed stops there, cleanly, and exits
    ``WAITING``. It names, by slot and the cast's role, the barn makers who wait for a plan (never by key or name:
    in the fixture a key is a first name), and wrote nothing past the barn step.
    Run again before any plan exists, it signs the same two accounts in, signs nobody up, and stops the same way.
    A plain teardown keeps the two accounts for the next run; ``teardown --all`` removes them and leaves nothing."""
    from scripts import seed_sample_barn
    from scripts.sample_barn import kept

    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    makers = _makers(sheet)
    assert len(makers) == 2
    gate = {"PAYWALL_GATE_ROLES": "barn_owner,horse_owner,trainer"}
    waiting = [f"  the {slot} barn's maker: the cast's {role}"
               for slot, role in zip(kept.SLOTS, ("barn_owner", "second_barn_manager"))]

    code, _, stopped = run_script(["seed", "--cast", str(FIXTURE)], **gate)
    assert code == seed_sample_barn.WAITING, stopped[-2000:]
    assert f"{running.WAITING} These barn makers have an account and no barn, and wait for a plan: 2." in stopped
    assert [line for line in stopped.splitlines() if line.startswith("  the ")] == waiting
    assert not {key.lower() for key in makers} & set(re.findall(r"[a-z0-9_]+", stopped.lower()))
    assert "run the seed again with the same cast and settings" in stopped
    assert "Packs built: none." in stopped and "Stopped part way" not in stopped and "Gaps:" not in stopped
    accounts = sorted(row["id"] for row in mongo_db.users.find({"sample_barn": True}))
    assert len(accounts) == 2
    assert {maker.slot: maker.barn_id for maker in kept.makers(mongo_db).values()} == {"first": None, "second": None}
    assert sorted(maker.user_id for maker in kept.makers(mongo_db).values()) == accounts
    assert "barns" not in mongo_db.list_collection_names()
    written = sorted(name for name in mongo_db.list_collection_names() if mongo_db[name].count_documents({}))
    # The barn step's own writes, measured: the sign-ups (accounts, sessions, address-confirmation tokens, the audit
    # trail) and the seed's record of each barn maker. Nothing a later step writes.
    assert written == sorted(["audit_log", "auth_tokens", kept.COLLECTION, "refresh_tokens", "users"]), written
    assert not [name for name in written if mongo_db[name].count_documents({"sample_barn": {"$ne": True}})], (
        "every row is tagged")

    code, _, again = run_script(["seed", "--cast", str(FIXTURE)], **gate)
    assert code == seed_sample_barn.WAITING, again[-2000:]
    assert [line for line in again.splitlines() if line.startswith("  the ")] == waiting
    assert "The barn makers' accounts and barns, kept for the next run (teardown --all removes them): 4 rows" in again
    assert sorted(row["id"] for row in mongo_db.users.find({})) == accounts, "signed in, not signed up again"

    code, _, refreshed = run_script(["teardown"], **gate)
    assert code == 0, refreshed[-2000:]
    assert "kept for the next run (teardown --all removes them): 4 rows in 2 collections." in refreshed
    assert sorted(row["id"] for row in mongo_db.users.find({})) == accounts

    code, _, removed = run_script(["teardown", "--all"], **gate)
    assert code == 0, removed[-2000:]
    assert "kept for the next run" not in removed and "Rows of a plan or a comp" not in removed
    assert not [name for name in mongo_db.list_collection_names() if mongo_db[name].count_documents({})]

    output = stopped + again + refreshed + removed
    names = {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    for row in sheet["people"]:
        names |= {row[field] for field in ("display_name", "email", "phone") if row.get(field)}
    assert not [name for name in names if name in output]
    assert PASSWORD not in output and "mongodb://" not in output


@pytest.mark.parametrize("command", [["seed", "--cast", str(FIXTURE)], ["check", "--cast", str(FIXTURE)],
                                     ["teardown"], ["teardown", "--all"], ["teardown", "--dry-run"]],
                         ids=["seed", "check", "teardown", "teardown-all", "teardown-dry-run"])
@pytest.mark.parametrize("value", ["a-value-that-is-never-printed", ""], ids=["set", "empty"])
@pytest.mark.parametrize("setting", settings.RETIRED_SETTINGS)
def test_a_retired_setting_stops_the_script_before_anything_is_loaded_and_names_only_the_setting(
        run_script, mongo_db, command, value, setting):
    """A setting an earlier design read and this seed does not: present at all, empty included, every command
    but ``status`` stops before the app or the database driver is loaded, says it was retired, and never prints
    its value."""
    from scripts import seed_sample_barn

    code, loaded, output = run_script(command, **{setting: value})
    assert code == seed_sample_barn.REFUSED and loaded == []
    assert f"Stopped before writing anything: {setting} was retired and must not be set" in output
    assert "teardown --all" in output
    assert "never-printed" not in output and PASSWORD not in output
    assert _nothing_written(mongo_db)


def test_teardown_all_is_the_only_option_that_removes_the_barn_makers(run_script, mongo_db):
    """The barn makers' accounts and barns, as the seed records them (``kept``): a plain teardown and its dry run
    keep them and say so; ``teardown --all --dry-run`` counts them and removes nothing; ``teardown --all``
    removes them. A row without the tag that names their account stays, and is counted."""
    from scripts.sample_barn import kept

    mongo_db.users.insert_many([{"id": "user-kept", "sample_barn": True}, {"id": "user-theirs"}])
    mongo_db.barns.insert_one({"id": "barn-kept", "sample_barn": True})
    mongo_db.account_memberships.insert_one({"id": "m-kept", "barn_id": "barn-kept", "user_id": "user-kept",
                                             "sample_barn": True})
    kept.record_account(mongo_db, "first", "user-kept")
    kept.record_barn(mongo_db, "first", "barn-kept")
    mongo_db.horses.insert_one({"id": "horse-ours", "barn_id": "barn-kept", "sample_barn": True})
    mongo_db.user_sessions.insert_one({"id": "session-kept", "user_id": "user-kept"})
    keeps = "The barn makers' accounts and barns, {verb} for the next run (teardown --all removes them): 4 rows in "
    keeps += "4 collections."

    code, _, status = run_script(["status"])
    assert code == 0 and keeps.format(verb="would be kept") in status

    for command, verb in ((["teardown", "--dry-run"], "would be kept"), (["teardown"], "kept")):
        code, _, output = run_script(command)
        assert code == 0 and keeps.format(verb=verb) in output, command
        assert "  user_sessions: 1" in output
    assert mongo_db.horses.count_documents({}) == 0
    assert sorted(name for name in mongo_db.list_collection_names() if mongo_db[name].count_documents(
        {"sample_barn": True})) == sorted(["account_memberships", "barns", kept.COLLECTION, "users"])

    code, _, output = run_script(["teardown", "--all", "--dry-run"])
    assert code == 0 and "Would remove 4 rows in 4 collections and 0 files." in output
    assert "kept for the next run" not in output
    assert mongo_db.users.count_documents({}) == 2

    code, _, output = run_script(["teardown", "--all"])
    assert code == 0 and "Removed 4 rows in 4 collections and 0 files." in output
    assert "kept for the next run" not in output and "  user_sessions: 1" in output
    assert [row["id"] for row in mongo_db.users.find({})] == ["user-theirs"]
    assert [row["id"] for row in mongo_db.user_sessions.find({})] == ["session-kept"]
    assert not [name for name in mongo_db.list_collection_names()
                if mongo_db[name].count_documents({"sample_barn": True})]
    for never in ("user-kept", "barn-kept", "session-kept", "horse-ours"):
        assert never not in output


def _made_not_recorded(mongo_db):
    """A barn maker the seed recorded without a barn, whose account the app moved into the barn it made: the rows
    a creation leaves when its reply, or the seed's record of it, was lost."""
    from scripts.sample_barn import kept

    kept.record_account(mongo_db, "first", "user-maker")
    mongo_db.users.insert_one({"id": "user-maker", "barn_id": "barn-made", "workspace": kept.IN_A_BARN,
                               "sample_barn": True})
    mongo_db.barns.insert_one({"id": "barn-made", kept.CREATED_BY: "user-maker", "sample_barn": True})
    mongo_db.account_memberships.insert_one({"id": "m-made", "barn_id": "barn-made", "user_id": "user-maker",
                                             "sample_barn": True})


def test_the_scripts_teardown_records_and_keeps_a_barn_made_and_not_recorded_and_status_only_counts_it(
        run_script, mongo_db):
    from scripts.sample_barn import kept

    _made_not_recorded(mongo_db)
    keeps = "The barn makers' accounts and barns, {verb} for the next run (teardown --all removes them): 4 rows in "
    keeps += "4 collections."
    for command, verb in ((["status"], "would be kept"), (["teardown", "--dry-run"], "would be kept")):
        code, _, output = run_script(command)
        assert code == 0 and keeps.format(verb=verb) in output, command
        assert kept.makers(mongo_db) == {"first": kept.Maker("first", "user-maker", None)}, command
    code, _, output = run_script(["teardown"])
    assert code == 0 and keeps.format(verb="kept") in output
    assert kept.makers(mongo_db) == {"first": kept.Maker("first", "user-maker", "barn-made")}
    assert "user-maker" not in output and "barn-made" not in output


def test_where_the_rows_do_not_agree_which_barn_a_maker_made_status_and_teardown_stop_and_change_nothing(
        run_script, mongo_db):
    """Two tagged barns name the maker as their creator: the seed, status, the teardown and its dry run stop, say
    which slot and what to do, print no value and change nothing. ``teardown --all`` removes as always."""
    from scripts import seed_sample_barn
    from scripts.sample_barn import kept

    _made_not_recorded(mongo_db)
    mongo_db.barns.insert_one({"id": "barn-twice", kept.CREATED_BY: "user-maker", "sample_barn": True})
    before = teardown.snapshot(mongo_db)
    said = ("the first barn's maker was recorded without a barn, and more than one barn names the account as its "
            "creator; barns that name the account as their creator: 2.")
    for command, stop in ((["seed", "--cast", str(FIXTURE)], "Stopped"), (["status"], "A refresh would stop"),
                          (["teardown", "--dry-run"], "Stopped"), (["teardown"], "Stopped")):
        code, _, output = run_script(command)
        assert code == seed_sample_barn.FAILED, command
        assert f"{stop} before removing anything: {said}" in output and "teardown --all" in output, command
        assert not [value for value in ("user-maker", "barn-made", "barn-twice") if value in output], command
        assert teardown.snapshot(mongo_db) == before, command
    code, _, output = run_script(["teardown", "--all"])
    assert code == 0 and teardown.count_tagged(mongo_db) == {}


SWITCH = "FACILITY_FEATURES"
LOCATIONS = "locations"
#: The one setting the training packs' switches share (lessons, the group lesson, the show), and the value that
#: turns every one of them on.
TRAINING_SETTING = screens.LESSONS_SWITCH.setting
TRAINING_ON = ",".join(sorted({switch.feature for pack in all_packs() for switch in pack.SWITCHES
                               if switch.setting == TRAINING_SETTING}))
TRAINING_PACKS = [pack.NAME for pack in all_packs()
                  if any(switch.setting == TRAINING_SETTING for switch in pack.SWITCHES)]
#: The office's switches: the vet's order's and the intake's packs, and the read of the people a broadcast would
#: reach. On in the run with the switch on, off in the other.
OFFICE = (orders, intake)
OFFICE_ON = {switch.setting: switch.feature
             for switch in (*orders.SWITCHES, *intake.SWITCHES, screens.BROADCASTS_SWITCH)}
STAFF_NOTES_SETTING = "CARE_STAFF_NOTES_ENABLED"   # the app mounts its staff-notes routes where this is on
STAFF_NOTES = "horse_staff_notes"                  # where the app keeps them (core/care_staff_notes)

# Rows that look like sample rows and are not: in the database before the script's seed, and there, unchanged,
# after its teardown.
LOOK_ALIKES = {
    "barns": [{"id": "barn_lookalike", "name": "named like the sample barn"}],
    "users": [{"id": "user_lookalike", "full_name": "named like a sample person", "demo_seed": True,
               "demo_seed_key": "an-older-seed"}],
    "horses": [{"id": "horse_lookalike", "name": "named like a sample horse", "barn_id": "barn_lookalike"}],
    "task_events": [{"id": "event_lookalike", "barn_id": "barn_lookalike", "event_type": "task.created",
                     "dispatched_at": "2026-01-01T00:00:00+00:00"}],
}


@pytest.mark.parametrize("switch", ["", LOCATIONS], ids=["switch-off", "switch-on"])
def test_the_script_seeds_checks_and_removes_a_barn_and_prints_no_name(run_script, mongo_db, switch):
    """The script itself, start to finish, in processes of its own against a database that holds only rows that
    look like sample rows and are not: it builds the barn without running the app's start-up, its check finds every
    read in order (and, run as if on the next day, names the reads that follow the app's clock instead of making
    them), and its teardown puts every collection back as it was. Once with the facility map's switch off in
    the process and once with it on. The run with the switch on also has the app's staff-notes routes on, mounted
    by ``server.py`` itself as the script's process starts the app: each care quirk is one staff note; and the
    training packs' switches on: the lessons, the group lesson and the show are built. The other run has the
    staff notes off (the quirks are counted, not written, and the run goes on) and the training switches off (the
    lessons are built; the group lesson and the show are not, and their reads are named as gaps). The office's
    switches follow the facility map's: with them on the vet's order and the intake are built and every read of
    rows 13, 15 and 19 is made; with them off neither pack is built and those reads are named as gaps. The
    fixture leaves the transfer's horse out (null), so row 20's reads are named, not made, in both runs.

    Nothing else writes to this database (no test's app is connected to it and the script starts none of the
    app's background jobs), so the comparison of every collection is exact."""
    for name, rows in LOOK_ALIKES.items():
        mongo_db[name].insert_many([dict(row) for row in rows])
    before = teardown.snapshot(mongo_db)
    assert sorted(before) == sorted(LOOK_ALIKES)
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    names = {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    names |= {sheet["barn"][key] for key in ("address", "second_barn_address", "town")}
    for row in sheet["people"]:
        names |= {row[field] for field in ("display_name", "email", "phone") if row.get(field)}
    outdoors = [row for row in sheet["horses"] if row["lives_in"] != "stall"]
    assert outdoors, "the fixture has horses that live outdoors"

    quirky = [row for row in sheet["horses"] if row.get("care_quirk")]
    assert quirky, "the fixture has horses with a care quirk"
    switches = {SWITCH: switch, STAFF_NOTES_SETTING: "true" if switch else "",
                TRAINING_SETTING: TRAINING_ON if switch else "",
                **{setting: feature if switch else "" for setting, feature in OFFICE_ON.items()}}

    code, _, seeded = run_script(["seed", "--cast", str(FIXTURE)], **switches)
    assert code == 0, seeded[-2000:]
    if switch:
        assert ("Packs built: people, grounds, places, herd, outdoors, quirks, history, today, updates, lessons, "
                "group, show, messages, orders, intake, sale, transfer." in seeded)
        assert "Pack not built" not in seeded and "left as gaps by a switch" not in seeded
        assert mongo_db.facility_placements.count_documents({"sample_barn": True}) == len(outdoors)
        assert "Care quirks not recorded" not in seeded
        assert sorted(row["text"] for row in mongo_db[STAFF_NOTES].find({"sample_barn": True})) == sorted(
            row["care_quirk"] for row in quirky)
    else:
        assert ("Packs built: people, grounds, herd, history, today, updates, lessons, messages, sale, transfer."
                in seeded)
        for pack in ("places", "outdoors"):
            assert f"Pack not built (gap): {pack}: off or missing in this environment: {SWITCH}={LOCATIONS}" in seeded
        assert TRAINING_PACKS == ["group", "show"]
        for pack in TRAINING_PACKS:
            assert f"Pack not built (gap): {pack}: off or missing in this environment: {TRAINING_SETTING}=" in seeded
        for pack in OFFICE:
            assert (f"Pack not built (gap): {pack.NAME}: off or missing in this environment: {pack.SWITCHES[0]}."
                    in seeded)
        assert "Screen rows left as gaps by a switch: 12, 13, 19." in seeded
        assert "facility_placements" not in mongo_db.list_collection_names()
        assert f"Pack not built (gap): quirks: off or missing in this environment: {STAFF_NOTES_SETTING}." in seeded
        assert (f"Care quirks not recorded: staff notes are off on this target ({STAFF_NOTES_SETTING}): "
                f"{len(quirky)} of {len(sheet['horses'])} horses carry one.") in seeded
        assert STAFF_NOTES not in mongo_db.list_collection_names()
    assert "waiting for approval" not in seeded
    assert "Sent: nothing." in seeded and "Outbound requests refused: 0." in seeded
    assert "Ran with APP_ENV test." in seeded
    assert mongo_db.horses.count_documents({"sample_barn": True}) == len(sheet["horses"])
    assert mongo_db.horses.count_documents({"sample_barn": True, "stall": {"$nin": [None, ""]}}) == (
        len(sheet["horses"]) - len(outdoors))
    untagged = teardown.snapshot(mongo_db, where={tags.TAG_FIELD: {"$ne": True}})
    assert untagged == before, "every row the script stored is tagged, and it changed no row it did not make"
    # The app's start-up was not run: it is what provisions the plan catalog.
    assert mongo_db.subscription_plans.count_documents({}) == 0

    seeded_day = running.seeded_for(mongo_db)
    assert seeded_day is not None, "the today pack set its urgent job"
    before_check = clock.anchor_now().today
    code, _, checked = run_script(["check", "--cast", str(FIXTURE)], **switches)
    after_check = clock.anchor_now().today
    if after_check != before_check:
        # Midnight at the barn fell while the check ran. The check settles once, before its reads, whether it runs
        # on the day the barn was seeded for, so a read of today's board made after midnight finds the day's urgent
        # job overdue. Checked again, wholly on the new day: nothing below is loosened.
        before_check = after_check
        code, _, checked = run_script(["check", "--cast", str(FIXTURE)], **switches)
        after_check = clock.anchor_now().today
    assert code == 0 and "Every read answered and held what its screen shows." in checked, checked[-2000:]
    assert f"and where {len(outdoors)} horses that live outdoors are shown." in checked
    # The reads that follow the app's clock are read where the check runs on the day the barn was seeded for, and
    # named, not made and not counted, on any other. The check reads that day from the barn and compares it with
    # the day it runs on: one day, unless midnight at the barn fell while it ran.
    for_today = [line for line in checked.splitlines() if line.startswith("  Read for today: ")]
    another_day = [line for line in checked.splitlines()
                   if line.startswith("  Not read: ") and "The barn was seeded for another day" in line]
    # Row 3's two reads, and with the training switches on row 5's three reads of the group date.
    clocked_rows = [row for row in screens.supplied_rows() for read in screens.screen(row).reads
                    if read.at_today and not screens.reads_off([("", read)], switches)]
    clocked = len(clocked_rows)
    assert clocked_rows == ([3, 3, 5, 5, 5] if switch else [3, 3])
    assert (len(for_today), len(another_day)) in {
        (clocked, 0) if day == seeded_day else (0, clocked) for day in (before_check, after_check)}
    starts = {f"row {row}: " for row in clocked_rows}
    assert all(line[len("  Read for today: "):][:7] in starts and "seed again" in line for line in for_today)
    assert all(line[len("  Not read: "):][:7] in starts and "seed again" in line for line in another_day)
    # Row 20 is not among them: every one of its reads is of the transfer's horse, which the fixture leaves out.
    shown = [row for row in (1, 2, 3, 4, 5, 12, 13, 15, 19)
             if (row != 3 or for_today) and (row not in (12, 13, 19) or switch)]
    transfer_reads = [line for line in checked.splitlines() if line.startswith("  Not read: row 20: ")
                      and "left out by the cast: parts.transfer_horse" in line]
    assert len(transfer_reads) == len(screens.row_reads([20]))
    assert f"behind rows {', '.join(str(row) for row in shown)} and the homes of" in checked
    # With the training switches off, the reads of the group date and of the show are named as gaps.
    gap_reads = [line for line in checked.splitlines() if line.startswith("  Not read (gap): row 5: ")]
    assert len(gap_reads) == (0 if switch else len(screens.reads_off(screens.row_reads([5]), switches)))
    not_read = [line for line in checked.splitlines() if "Not read (gap): row 12: barn_manager GET " in line]
    assert len(not_read) == (0 if switch else 2)
    assert all(f"{SWITCH}={LOCATIONS}" in line for line in not_read)
    office_gaps = [line for line in checked.splitlines()
                   if line.startswith(("  Not read (gap): row 13: ", "  Not read (gap): row 15: ",
                                       "  Not read (gap): row 19: "))]
    assert len(office_gaps) == (0 if switch else len(screens.reads_off(screens.row_reads([13, 15, 19]), switches)))

    # The same check on the day after the barn was seeded for, at any hour: the reads that follow the app's clock
    # are named and neither made nor counted, row 3 is not among the rows checked, and every other read holds.
    code, _, next_day = run_script(["check", "--cast", str(FIXTURE)], anchor=seeded_day + dt.timedelta(days=1),
                                   **switches)
    assert code == 0 and "Every read answered and held what its screen shows." in next_day, next_day[-2000:]
    assert not [line for line in next_day.splitlines() if line.startswith("  Read for today: ")]
    assert len([line for line in next_day.splitlines() if line[len("  Not read: "):][:7] in starts
                and line.startswith("  Not read: ")
                and "The barn was seeded for another day; seed again before a capture." in line]) == clocked
    assert f"behind rows {', '.join(str(row) for row in shown if row != 3)} and the homes of" in next_day
    assert _reads_checked(next_day) == _reads_checked(checked) - len(for_today)

    assert teardown.snapshot(mongo_db, where={tags.TAG_FIELD: {"$ne": True}}) == before, "the check added tagged rows only"

    # A plain teardown keeps the two barn makers' accounts and barns for the next run; teardown --all removes them.
    code, _, refreshed = run_script(["teardown"])
    assert code == 0, refreshed[-2000:]
    assert "The barn makers' accounts and barns, kept for the next run (teardown --all removes them): " in refreshed
    assert mongo_db.users.count_documents({"sample_barn": True}) == 2
    assert mongo_db.barns.count_documents({"sample_barn": True}) == 2
    assert mongo_db.horses.count_documents({"sample_barn": True}) == 0
    code, _, removed = run_script(["teardown", "--all"])
    assert code == 0, removed[-2000:]
    assert "kept for the next run" not in removed and "Rows of a plan or a comp" not in removed
    assert teardown.snapshot(mongo_db) == before, "every collection is as it was, look-alikes included"

    output = seeded + checked + next_day + refreshed + removed
    assert not [name for name in names if name in output]
    assert PASSWORD not in output and "mongodb://" not in output
    assert "INFO" not in output and "WARNING" not in output, "the app's own log lines are not printed"
