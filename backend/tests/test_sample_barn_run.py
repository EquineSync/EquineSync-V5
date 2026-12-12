"""Every way the sample barn writes goes through one gate (``run.require_locks``): the environment's two locks,
then both asked again of the server that was reached. ``run.seed``, ``run.remove`` and ``run.check`` each stop at
it before a row is read or written, and before the app is asked for anything."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, locks, settings
from scripts.sample_barn import run as running

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"

LOCAL = {"APP_ENV": "development", "MONGO_URL": "mongodb://localhost:27017", "DB_NAME": "equinesync_local",
         locks.SECOND_SETTING: "equinesync_local", settings.PASSWORD_SETTING: "not-a-real-password"}
REMOTE = {"APP_ENV": "staging", "MONGO_URL": "mongodb://member-00.example.net:27017,member-01.example.net:27017/",
          "DB_NAME": locks.STAGING_DATABASE, locks.SECOND_SETTING: locks.STAGING_DATABASE,
          settings.PASSWORD_SETTING: "not-a-real-password"}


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
