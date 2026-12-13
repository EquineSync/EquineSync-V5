"""The sample barn never runs against production: two independent locks.

Lock one refuses anything that looks like production. Lock two needs a second
setting that only staging and a local machine carry. Each is tested alone, so
removing either one fails a named test here:

- lock one removed: ``test_lock_one_alone_refuses_production_when_lock_two_passes``
- lock two removed: ``test_lock_two_alone_refuses_when_lock_one_passes``
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from scripts.sample_barn import locks

BACKEND = Path(__file__).resolve().parents[1]

LOCAL = {
    "APP_ENV": "development",
    "MONGO_URL": "mongodb://localhost:27017",
    "DB_NAME": "equinesync_local",
    locks.SECOND_SETTING: "equinesync_local",
}
STAGING = {
    "APP_ENV": "staging",
    "MONGO_URL": "mongodb+srv://seed:not-a-real-secret@staging-cluster.example.mongodb.net/?retryWrites=true",
    "DB_NAME": locks.STAGING_DATABASE,
    locks.SECOND_SETTING: locks.STAGING_DATABASE,
}
PRODUCTION_URL = "mongodb+srv://seed:not-a-real-secret@esproduction.example.mongodb.net/?retryWrites=true"


def _with(base, **changes):
    env = dict(base)
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


# ---- both locks pass only for a local machine and for staging ------------------------------------------------

def test_a_local_database_passes_both_locks():
    assert locks.refusal(LOCAL) is None
    locks.require_unlocked(LOCAL)


def test_the_staging_database_passes_both_locks():
    assert locks.refusal(STAGING) is None


# ---- lock one: production is refused, whatever lock two says -------------------------------------------------

LOCK_ONE_CASES = {
    "environment named production": _with(STAGING, APP_ENV="production"),
    "environment named prod": _with(STAGING, APP_ENV="prod"),
    "environment name in capitals": _with(STAGING, APP_ENV=" Production "),
    "the production database": _with(STAGING, DB_NAME="equinesync_production",
                                     **{locks.SECOND_SETTING: "equinesync_production"}),
    "an older production database name": _with(STAGING, DB_NAME="equinesync",
                                               **{locks.SECOND_SETTING: "equinesync"}),
    "a database with prod in its name": _with(LOCAL, DB_NAME="copy_of_prod", **{locks.SECOND_SETTING: "copy_of_prod"}),
    "the production cluster": _with(STAGING, MONGO_URL=PRODUCTION_URL),
    "the production cluster among several hosts": _with(
        STAGING, MONGO_URL="mongodb://one.example.net:27017,esproduction.example.net:27017/"),
    "a live payment key": _with(STAGING, STRIPE_API_KEY="sk_live_not_a_real_key"),
    "a live restricted payment key": _with(LOCAL, STRIPE_API_KEY="rk_live_not_a_real_key"),
}


@pytest.mark.parametrize("case", sorted(LOCK_ONE_CASES))
def test_lock_one_refuses_production(case):
    env = LOCK_ONE_CASES[case]
    assert locks.production_refusal(env) is not None
    assert locks.refusal(env) is not None
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


def test_lock_one_alone_refuses_production_when_lock_two_passes():
    """The mutant test for lock one. The second setting is present and fits the staging database, so lock two
    passes; only lock one stands between this environment and a write."""
    env = _with(STAGING, APP_ENV="production")
    assert locks.second_lock_refusal(env) is None
    assert locks.refusal(env) == "APP_ENV names production"
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


def test_lock_one_says_nothing_about_a_non_production_environment():
    assert locks.production_refusal(_with(STAGING, **{locks.SECOND_SETTING: None})) is None


# ---- the production cluster, however the connection spells it --------------------------------------------------

@pytest.mark.parametrize("url", [
    "mongodb+srv://%65sproduction.example.mongodb.net/",
    "mongodb+srv://seed:not-a-real-secret@%45SPRODUCTION.example.mongodb.net/?retryWrites=true",
    "mongodb://esproduction-shard-00-00.example.mongodb.net:27017,esproduction-shard-00-01.example.mongodb.net:27017/",
    "mongodb://%65sproduction-shard-00-02.example.mongodb.net:27017/",
    "mongodb+srv://esproduction-pl-0.example.mongodb.net/",
    "mongodb+srv://seed:not-a-real?secret@esproduction.example.mongodb.net/?retryWrites=true",
    "mongodb+srv://seed:not?a@real-secret@esproduction.example.mongodb.net/admin",
], ids=["a seed list with an escaped letter", "a seed list with an escaped capital", "member hosts",
        "an escaped member host", "an endpoint host", "a password with an unescaped question mark",
        "a password with an unescaped question mark and at-sign"])
def test_lock_one_refuses_the_production_cluster_however_the_connection_spells_it(url):
    """The driver reads an escaped letter as the letter, and a cluster's members and endpoints carry its name with
    a suffix. Lock two passes each of these (the staging name on a remote host), so only lock one refuses."""
    env = _with(STAGING, MONGO_URL=url)
    assert locks.second_lock_refusal(env) is None
    assert locks.production_refusal(env) == "MONGO_URL names the production cluster"
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


@pytest.mark.parametrize("url", [
    "mongodb+srv://esproductionx.example.mongodb.net/",
    "mongodb+srv://not-esproduction.example.mongodb.net/",
    "mongodb://staging.esproduction.example.net:27017/",
], ids=["a longer first name", "the name as a suffix", "the name further along"])
def test_lock_one_reads_the_cluster_from_the_first_part_of_the_host_name_only(url):
    assert locks.production_refusal(_with(STAGING, MONGO_URL=url)) is None


@pytest.mark.parametrize("url", [
    "mongodb+srv://staging%2Fcluster.example.mongodb.net/",
    "mongodb+srv://one.example.net,two.example.net/",
    "mongodb+srv://staging cluster.example.net/",
    "mongodb+srv://%zz.example.net/",
    "mongodb+srv://staging-cluster.example.mongodb.net?retryWrites=true",
    "mongodb+srv://seed:not?a@real-secret@esproduction.example.mongodb.net/",
], ids=["an escaped slash", "two names", "a space", "a broken escape", "options with no slash before them",
        "a question mark before a slash with nothing after it"])
def test_a_seed_list_name_that_is_not_a_plain_host_name_cannot_be_read(url):
    """The last two the driver refuses too: with nothing after the first slash, a question mark before it is taken
    for options with no slash before them."""
    env = _with(STAGING, MONGO_URL=url)
    assert locks.second_lock_refusal(env) == "MONGO_URL could not be read"
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


@pytest.mark.parametrize("url", [
    "mongodb://es%C2%ADproduction-shard-00-00.example.mongodb.net:27017/",
    "mongodb://%EF%BD%85%EF%BD%93production-shard-00-00.example.mongodb.net:27017/",
    "mongodb://esproduction-shard-00-00%E3%80%82example%E3%80%82mongodb%E3%80%82net:27017/",
    "mongodb://staging.example.net:27017,es%C2%ADproduction-shard-00-01.example.mongodb.net:27017/",
], ids=["a soft hyphen", "full-width letters", "a full stop that is not a dot", "one of two members"])
def test_a_member_host_that_is_not_spelled_plainly_cannot_be_read(url):
    """A name is looked up after the system has folded it: a soft hyphen is dropped, a full-width letter becomes a
    plain one, an ideographic full stop becomes a dot. Each of these would be looked up as a member of the
    production cluster while its spelling says otherwise, so the URL is not read at all."""
    env = _with(STAGING, MONGO_URL=url)
    assert locks._hosts(url) is None
    assert locks.second_lock_refusal(env) == "MONGO_URL could not be read"
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


@pytest.mark.parametrize("url, hosts", [
    ("mongodb://127.0.0.1:27017/", {"127.0.0.1"}),
    ("mongodb://[::1]:27017/", {"::1"}),
    ("mongodb://%2Ftmp%2Fmongodb-27017.sock", {"/tmp/mongodb-27017.sock"}),
    ("mongodb://one.example.net:27017,two.example.net:27017/", {"one.example.net", "two.example.net"}),
], ids=["an address", "a bracketed address", "a socket path", "two plain names"])
def test_plainly_spelled_member_hosts_are_still_read(url, hosts):
    assert locks._hosts(url) == hosts


# ---- lock two: the second setting ----------------------------------------------------------------------------

LOCK_TWO_CASES = {
    "the second setting absent": _with(STAGING, **{locks.SECOND_SETTING: None}),
    "the second setting blank": _with(STAGING, **{locks.SECOND_SETTING: "  "}),
    "the second setting names another database": _with(STAGING, **{locks.SECOND_SETTING: "equinesync_local"}),
    "a remote database that is not staging": _with(STAGING, DB_NAME="some_other_database",
                                                   **{locks.SECOND_SETTING: "some_other_database"}),
    "no database named": _with(LOCAL, DB_NAME=None),
    "no connection named": _with(LOCAL, MONGO_URL=None),
    "an unreadable connection": _with(LOCAL, MONGO_URL="postgres://localhost/app"),
    "this machine mixed with another host": _with(
        LOCAL, MONGO_URL="mongodb://localhost:27017,db.example.net:27017/"),
    "a seed list that only looks local": _with(LOCAL, MONGO_URL="mongodb+srv://localhost.example.net/"),
}


@pytest.mark.parametrize("case", sorted(LOCK_TWO_CASES))
def test_lock_two_refuses(case):
    env = LOCK_TWO_CASES[case]
    assert locks.production_refusal(env) is None, "this case must be refused by lock two alone"
    assert locks.second_lock_refusal(env) is not None
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


def test_lock_two_alone_refuses_when_lock_one_passes():
    """The mutant test for lock two. Nothing here looks like production, so lock one passes; the run is refused
    only because the second setting is absent."""
    env = _with(STAGING, **{locks.SECOND_SETTING: None})
    assert locks.production_refusal(env) is None
    assert locks.refusal(env) == f"{locks.SECOND_SETTING} is not set"
    with pytest.raises(locks.Refused):
        locks.require_unlocked(env)


def test_lock_two_refuses_a_production_it_has_never_heard_of():
    """An allow-list, not a deny-list: a remote database is refused unless it is the staging database, even when
    nothing about it says production."""
    env = _with(STAGING, MONGO_URL="mongodb+srv://seed:not-a-real-secret@customers.example.mongodb.net/",
                DB_NAME="customers", **{locks.SECOND_SETTING: "customers"})
    assert locks.production_refusal(env) is None
    assert locks.second_lock_refusal(env) is not None


@pytest.mark.parametrize("url", [
    "mongodb://localhost:27017", "mongodb://127.0.0.1:27017/", "mongodb://[::1]:27017/?replicaSet=rs0",
    "mongodb://localhost:27017,127.0.0.1:27018/",
], ids=["name", "ipv4", "ipv6", "two-local-hosts"])
def test_lock_two_accepts_any_database_on_this_machine(url):
    assert locks.second_lock_refusal(_with(LOCAL, MONGO_URL=url)) is None


# ---- the locks share nothing, and there is no way round them ------------------------------------------------

def test_no_refusal_quotes_a_value():
    secret = "not-a-real-secret"
    for env in list(LOCK_ONE_CASES.values()) + list(LOCK_TWO_CASES.values()):
        reason = locks.refusal(env)
        assert reason
        assert secret not in reason and "mongodb" not in reason
        for name in ("MONGO_URL", "DB_NAME", "STRIPE_API_KEY", locks.SECOND_SETTING):
            value = (env.get(name) or "").strip()
            assert not value or value not in reason, name


def test_the_connected_database_must_be_the_one_the_locks_checked():
    locks.require_same_database(LOCAL, "equinesync_local")
    with pytest.raises(locks.Refused):
        locks.require_same_database(LOCAL, "equinesync_production")


def test_the_staging_database_name_is_the_one_the_app_pins():
    from core import google_calendar_sync
    from scripts import migrate_c72_ledger_turnout as migration

    assert locks.STAGING_DATABASE == google_calendar_sync.STAGING_DATABASE == migration.STAGING_DB
    assert migration.PRODUCTION_DB in locks.PRODUCTION_DATABASES
    assert locks.PRODUCTION_HOST_PREFIX == migration.PRODUCTION_HOST_PREFIX


def test_the_locks_import_nothing_from_the_app():
    """The locks run before the app is imported (importing the app connects to the database)."""
    for name in ("__init__.py", "locks.py", "clock.py", "settings.py", "cast.py"):
        tree = ast.parse((BACKEND / "scripts" / "sample_barn" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            for module in modules:
                root = module.split(".")[0]
                assert root not in ("core", "routes", "server", "mailer", "notifications", "motor"), (name, module)
                assert not module.startswith("scripts.") or module.startswith("scripts.sample_barn"), (name, module)


def test_there_is_no_override_flag():
    """Rule: no flag turns a lock off. The script takes no option that names production or an override, and reads
    no setting that skips a lock."""
    script = (BACKEND / "scripts" / "seed_sample_barn.py").read_text(encoding="utf-8")
    package = "".join(path.read_text(encoding="utf-8")
                      for path in sorted((BACKEND / "scripts" / "sample_barn").rglob("*.py")))
    for text in (script, package):
        lowered = text.lower()
        for word in ("allow-prod", "allow_prod", "--force", "--override", "skip_lock", "skip-lock", "no_lock"):
            assert word not in lowered, word


# ---- the locks, asked again of the server ----------------------------------------------------------------
#
# The environment can pass both locks and still point at the wrong server: a ``mongodb://`` address names a
# cluster's member hosts, which carry no production prefix, and a port on this machine can be forwarded to
# another server. So each lock is asked again of the server itself, after connecting and before the first write.

# A member-host address of a cluster, with the staging database's name: both environment locks pass.
MEMBER_HOSTS = _with(STAGING, MONGO_URL="mongodb://seed:not-a-real-secret@member-00.example.net:27017,"
                                        "member-01.example.net:27017/?tls=true")
STAGING_SERVER = ["admin", "local", locks.STAGING_DATABASE]
LOCAL_SERVER = ["admin", "config", "local", "equinesync_local"]


def test_a_local_and_a_staging_server_pass_both_server_checks():
    assert locks.server_production_refusal(LOCAL_SERVER) is None
    assert locks.server_target_refusal(LOCAL, LOCAL_SERVER) is None
    assert locks.server_production_refusal(STAGING_SERVER) is None
    assert locks.server_target_refusal(STAGING, STAGING_SERVER) is None
    locks.require_server_unlocked(LOCAL, LOCAL_SERVER)
    locks.require_server_unlocked(STAGING, STAGING_SERVER)


@pytest.mark.parametrize("name", ["equinesync_production", "equinesync", "equinesync_app", "Copy_Of_PROD"],
                         ids=["the production database", "an older production name", "another older name",
                              "prod in a name"])
def test_the_server_check_of_lock_one_refuses_a_server_that_holds_a_production_database(name):
    names = STAGING_SERVER + [name]
    assert locks.server_production_refusal(names) == "the server holds a production database"
    assert locks.server_target_refusal(STAGING, names) is None, "lock two's check does not decide this"
    with pytest.raises(locks.Refused) as refused:
        locks.require_server_unlocked(STAGING, names)
    assert name not in str(refused.value)


def test_a_member_host_address_with_the_staging_name_is_refused_by_the_server():
    """The environment passes both locks; the server it reaches holds production's database, and says so."""
    assert locks.refusal(MEMBER_HOSTS) is None
    on_the_server = ["admin", "local", locks.STAGING_DATABASE, "equinesync_production"]
    assert locks.server_production_refusal(on_the_server) == "the server holds a production database"
    assert locks.server_target_refusal(MEMBER_HOSTS, on_the_server) is None, "only lock one's check refuses this"
    with pytest.raises(locks.Refused) as refused:
        locks.require_server_unlocked(MEMBER_HOSTS, on_the_server)
    assert str(refused.value) == "the server holds a production database"


def test_a_forwarded_port_to_a_production_server_is_refused_by_the_server():
    """A database on this machine passes lock two; the server behind the port holds production's database."""
    assert locks.refusal(LOCAL) is None
    with pytest.raises(locks.Refused) as refused:
        locks.require_server_unlocked(LOCAL, LOCAL_SERVER + ["equinesync_production"])
    assert str(refused.value) == "the server holds a production database"


def test_the_server_check_of_lock_two_refuses_a_remote_database_that_does_not_exist_yet():
    """The seed creates no database on a host the URL names as remote."""
    names = ["admin", "local", "some_other_database"]
    assert locks.server_production_refusal(names) is None, "lock one's check does not decide this"
    assert locks.server_target_refusal(STAGING, names) == "the target database does not exist on the remote server"
    assert locks.server_target_refusal(MEMBER_HOSTS, names) == "the target database does not exist on the remote server"
    with pytest.raises(locks.Refused):
        locks.require_server_unlocked(STAGING, names)


def test_a_database_on_this_machine_may_be_created_by_the_seed():
    assert locks.server_target_refusal(LOCAL, ["admin", "local"]) is None


def test_the_server_checks_and_the_environment_checks_share_one_name_rule():
    for name in sorted(locks.PRODUCTION_DATABASES) + ["copy_of_prod"]:
        assert locks.production_database_name(name)
        assert locks.production_refusal(_with(LOCAL, DB_NAME=name)) == "DB_NAME names a production database"
        assert locks.server_production_refusal([name]) is not None
    assert not locks.production_database_name(locks.STAGING_DATABASE)


@pytest.mark.parametrize("names", [None, "not a list"], ids=["could not be read", "not a list of names"])
def test_names_that_cannot_be_read_refuse(names):
    assert locks.server_production_refusal(names) == "the server's database names could not be read"
    assert locks.server_target_refusal(STAGING, names) == "the server's database names could not be read"
    with pytest.raises(locks.Refused):
        locks.require_server_unlocked(LOCAL, names)


# ---- an address with a zone -------------------------------------------------------------------------------

@pytest.mark.parametrize("address, on_this_machine", [
    ("::1%lo", True), ("::1", True), ("127.0.0.1", True),
    ("fe80::1%eth0", False), ("fe80::1", False), ("fe80::1%lo", False), ("%", False), ("10.0.0.5%eth0", False),
], ids=["loopback with a zone", "loopback", "loopback v4", "link-local with a zone", "link-local",
        "link-local on the loopback interface", "only a zone mark", "a private address with a zone"])
def test_an_address_is_judged_without_its_zone(address, on_this_machine):
    """A zone id names the interface an address is reached through; a link-local address there can be another
    machine. Link-local is not loopback."""
    assert locks._loopback_address(address) is on_this_machine


def test_a_link_local_host_does_not_pass_lock_two_as_this_machine():
    env = _with(LOCAL, MONGO_URL="mongodb://[fe80::1%25eth0]:27017/")
    assert locks.second_lock_refusal(env) is not None


# ---- a name that says it is this machine ------------------------------------------------------------------

@pytest.mark.parametrize("name", ["localhost", "db.localhost", "localhost.localdomain", "ip6-localhost"])
def test_a_local_sounding_name_is_this_machine_only_where_it_leads_here(name, monkeypatch):
    """A name is looked up, whatever it is called: one that leads to another machine is another machine. Lock two
    then wants the staging database, and the server check wants the target to exist already."""
    monkeypatch.setattr(locks, "_addresses", lambda name: ["203.0.113.7"])
    env = _with(LOCAL, MONGO_URL=f"mongodb://{name}:27017/")
    assert locks.second_lock_refusal(env) == "DB_NAME is not the staging database, and MongoDB is not on this machine"
    assert (locks.server_target_refusal(env, ["admin", "local"])
            == "the target database does not exist on the remote server")


@pytest.mark.parametrize("name", ["localhost", "db.localhost"])
def test_a_name_that_leads_only_here_is_this_machine(name, monkeypatch):
    monkeypatch.setattr(locks, "_addresses", lambda name: ["127.0.0.1", "::1"])
    assert locks.second_lock_refusal(_with(LOCAL, MONGO_URL=f"mongodb://{name}:27017/")) is None


def test_a_name_that_cannot_be_looked_up_is_not_this_machine(monkeypatch):
    def fails(name):
        raise OSError("no such name")
    monkeypatch.setattr(locks, "_addresses", fails)
    assert locks.second_lock_refusal(_with(LOCAL, MONGO_URL="mongodb://db.localhost:27017/")) is not None
