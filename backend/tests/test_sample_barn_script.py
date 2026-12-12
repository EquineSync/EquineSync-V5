"""``scripts/seed_sample_barn.py`` stops before it loads the app, opens a connection or writes anything when a
lock refuses, the cast is missing or wrong, or a password is missing. What it prints names a setting or a place in
the cast file, never a value.

Each case runs the script in a process of its own, so "the app was not loaded" is a fact about that process.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from scripts.sample_barn import locks, settings

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = BACKEND / "tests" / "fixtures" / "sample_barn_cast.json"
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
from scripts import seed_sample_barn
code = seed_sample_barn.main({argv!r})
held = sorted(name for name in ("server", "core.db", "motor", "mailer", "notifications") if name in sys.modules)
print("PROBE " + json.dumps({{"code": code, "loaded": held + ["a database client"] * len(clients)}}))
"""


@pytest.fixture
def run_script(mongo_url, mongo_db):
    """Run the script against the test's own (empty) database. Returns (exit code, modules loaded, output)."""
    def run(argv, **changes):
        env = {
            "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
            "APP_ENV": "test", "MONGO_URL": mongo_url, "DB_NAME": mongo_db.name,
            locks.SECOND_SETTING: mongo_db.name, settings.PASSWORD_SETTING: PASSWORD,
            "JWT_SECRET": "test-only-secret-for-the-sample-barn-script",
            # Set, so a developer's own settings file cannot supply them.
            "STRIPE_API_KEY": "", "RESEND_API_KEY": "",
        }
        env.update(changes)
        done = subprocess.run([sys.executable, "-c", PROBE.format(backend=str(BACKEND), argv=list(argv))],
                              env=env, capture_output=True, text=True, timeout=300, cwd=str(BACKEND.parent))
        output = done.stdout + done.stderr
        probe = [line for line in done.stdout.splitlines() if line.startswith("PROBE ")]
        assert probe, output
        result = json.loads(probe[-1][len("PROBE "):])
        return result["code"], result["loaded"], output.replace(probe[-1], "")
    return run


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
                                     ["teardown"], ["teardown", "--dry-run"], ["status"]],
                         ids=["seed", "check", "teardown", "teardown-dry-run", "status"])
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


def test_a_refusal_by_the_server_says_nothing_was_written(monkeypatch, capsys, mongo_db):
    """Past the environment's locks the server has been asked which databases it holds, so the script no longer
    says nothing was read. The reason is the lock's own words."""
    from scripts import seed_sample_barn

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    monkeypatch.setenv(locks.SECOND_SETTING, mongo_db.name)
    monkeypatch.setenv(settings.PASSWORD_SETTING, PASSWORD)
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


def test_on_a_target_that_asks_for_payment_first_the_script_stops_names_the_step_and_its_teardown_leaves_nothing(
        run_script, mongo_db):
    """Payment before access for barn owners (the app's PAYWALL_GATE_ROLES). The barn's creation is refused, the
    script says which step and with what answer, and the teardown removes the one account the run had made."""
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    gate = {"PAYWALL_GATE_ROLES": "barn_owner,horse_owner,trainer"}

    code, _, stopped = run_script(["seed", "--cast", str(FIXTURE)], **gate)
    assert code == 1, stopped[-2000:]
    assert "Stopped part way: POST /barn-access/create answered 402 (payment_required)." in stopped
    assert "Every row written so far is tagged; run the teardown, or the seed again." in stopped
    assert "The app asked for payment before access at that step." in stopped
    assert "a person who creates a barn" in stopped and "Packs built" not in stopped
    assert mongo_db.users.count_documents({"sample_barn": True}) == 1 and "barns" not in mongo_db.list_collection_names()
    assert not [name for name in mongo_db.list_collection_names()
                if mongo_db[name].count_documents({"sample_barn": {"$ne": True}})], "every row is tagged"

    code, _, removed = run_script(["teardown"], **gate)
    assert code == 0, removed[-2000:]
    assert not [name for name in mongo_db.list_collection_names() if mongo_db[name].count_documents({})]

    output = stopped + removed
    names = {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    for row in sheet["people"]:
        names |= {row[field] for field in ("display_name", "email", "phone") if row.get(field)}
    assert not [name for name in names if name in output]
    assert PASSWORD not in output and "mongodb://" not in output


SWITCH = "FACILITY_FEATURES"
LOCATIONS = "locations"


@pytest.mark.parametrize("switch", ["", LOCATIONS], ids=["switch-off", "switch-on"])
def test_the_script_seeds_checks_and_removes_a_barn_and_prints_no_name(run_script, mongo_db, switch):
    """The script itself, start to finish, in processes of its own against an empty database: it builds the barn
    without running the app's start-up, its check finds every read in order, and its teardown leaves nothing.
    Once with the packs' one switch off in the process and once with it on."""
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    names = {row["name"] for row in sheet["horses"]} | {sheet["barn"]["name"], sheet["barn"]["second_barn"]}
    names |= {sheet["barn"][key] for key in ("address", "second_barn_address", "town")}
    for row in sheet["people"]:
        names |= {row[field] for field in ("display_name", "email", "phone") if row.get(field)}
    outdoors = [row for row in sheet["horses"] if row["lives_in"] != "stall"]
    assert outdoors, "the fixture has horses that live outdoors"

    code, _, seeded = run_script(["seed", "--cast", str(FIXTURE)], **{SWITCH: switch})
    assert code == 0, seeded[-2000:]
    if switch:
        assert "Packs built: people, grounds, places, herd, outdoors." in seeded
        assert "Pack not built" not in seeded and "left as gaps by a switch" not in seeded
        assert mongo_db.facility_placements.count_documents({"sample_barn": True}) == len(outdoors)
    else:
        assert "Packs built: people, grounds, herd." in seeded
        for pack in ("places", "outdoors"):
            assert f"Pack not built (gap): {pack}: off or missing in this environment: {SWITCH}={LOCATIONS}" in seeded
        assert "Screen rows left as gaps by a switch: 12." in seeded
        assert "facility_placements" not in mongo_db.list_collection_names()
    assert "waiting for approval" not in seeded
    assert "Sent: nothing." in seeded and "Outbound requests refused: 0." in seeded
    assert "Ran with APP_ENV test." in seeded
    assert mongo_db.horses.count_documents({"sample_barn": True}) == len(sheet["horses"])
    assert mongo_db.horses.count_documents({"sample_barn": True, "stall": {"$nin": [None, ""]}}) == (
        len(sheet["horses"]) - len(outdoors))
    assert not [name for name in mongo_db.list_collection_names()
                if mongo_db[name].count_documents({"sample_barn": {"$ne": True}})], "every row is tagged"
    # The app's start-up was not run: it is what provisions the plan catalog.
    assert mongo_db.subscription_plans.count_documents({}) == 0

    code, _, checked = run_script(["check", "--cast", str(FIXTURE)], **{SWITCH: switch})
    assert code == 0 and "Every read answered and held what its screen shows." in checked, checked[-2000:]
    assert f"and where {len(outdoors)} horses that live outdoors are shown." in checked
    assert "behind rows 1, 12 and the homes of" in checked
    not_read = [line for line in checked.splitlines() if "Not read (gap): row 12: barn_manager GET " in line]
    assert len(not_read) == (0 if switch else 2)
    assert all(f"{SWITCH}={LOCATIONS}" in line for line in not_read)

    code, _, removed = run_script(["teardown"])
    assert code == 0, removed[-2000:]
    assert not [name for name in mongo_db.list_collection_names() if mongo_db[name].count_documents({})]

    output = seeded + checked + removed
    assert not [name for name in names if name in output]
    assert PASSWORD not in output and "mongodb://" not in output
    assert "INFO" not in output and "WARNING" not in output, "the app's own log lines are not printed"
