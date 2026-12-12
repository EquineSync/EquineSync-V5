"""The two locks that keep the sample barn out of production.

Both must pass before the seed or the teardown imports the app, connects to a
database or writes anything. There is no flag that overrides either.

Lock one (``production_refusal``) refuses anything that looks like production.
It is a deny-list: each sign of production refuses on its own.

Lock two (``second_lock_refusal``) needs a second setting that only staging
and a local machine carry. It is an allow-list: it names the only two places a
sample barn may be written, and anything else is refused, including a
production this module has never heard of.

The two share no decision. Lock one never asks whether the target is staging;
lock two never asks whether it is production. Removing either leaves the other
standing, and ``tests/test_sample_barn_locks.py`` fails for each removal.

The seed is run from a shell, against the database that shell's ``MONGO_URL``
and ``DB_NAME`` name. The environment name is not relied on to tell staging
and production apart: what the seed must never touch is the production
*database*, so the locks read the connection as well as the environment name.

Each lock is asked twice. First of the environment, before anything is
imported or connected. Then of the server itself, after connecting and before
the first write (``require_server_unlocked``), because the environment can
pass both locks and still reach the wrong server: an address that names a
cluster's member hosts carries no production name, and a port on this machine
can be forwarded to another server. The server is asked which databases it
holds: lock one refuses a server that holds a production database, and lock
two refuses to create the target on a server that is not on this machine.

A refusal never echoes a connection string, a database name or any other
value.

Nothing here imports from the app.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Any, Mapping, Optional, Set

#: The setting lock two needs. Its value is the database the run is meant for.
SECOND_SETTING = "SAMPLE_BARN_DATABASE"

#: The staging API's database: the same name ``core/google_calendar_sync``
#: pins as ``STAGING_DATABASE`` and ``scripts/migrate_c72_ledger_turnout``
#: pins as ``STAGING_DB``. ``tests/test_sample_barn_locks.py`` keeps the three
#: equal.
STAGING_DATABASE = "equinesync_gate_d_app_development"

#: Database names that are, or have been, production's: the production
#: database (``scripts/migrate_c72_ledger_turnout.PRODUCTION_DB``) and the
#: names ``scripts/apg_p01a_staging_specimens.REFUSED_DB_NAMES`` refuses.
#: Written as a set under that same name because that is the one form in
#: which the repository's display-name guard (``scripts/check_brand_spelling``)
#: reads the bare name as a database and not as the product's name misspelt.
REFUSED_DB_NAMES = {"equinesync_production", "equinesync", "equinesync_app"}
PRODUCTION_DATABASES = frozenset(REFUSED_DB_NAMES)

#: The production cluster's host prefix
#: (``scripts/migrate_c72_ledger_turnout.PRODUCTION_HOST_PREFIX``).
PRODUCTION_HOST_PREFIX = "esproduction."

_SRV = "srv:"   # marks a DNS seed list's host, judged by its name alone
_LIVE_KEY_PREFIXES = ("sk_live", "rk_live")


def _clean(env: Mapping[str, str], name: str) -> str:
    return (env.get(name) or "").strip()


def _hosts(url: str) -> Optional[Set[str]]:
    """The hosts a MongoDB URL names, or None when it cannot be read."""
    if url.startswith("mongodb+srv://"):
        rest = url[len("mongodb+srv://"):]
        host = rest.split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return {_SRV + host} if host else None
    if not url.startswith("mongodb://"):
        return None
    from pymongo.uri_parser import parse_uri
    try:
        hosts = {host for host, _ in parse_uri(url)["nodelist"]}
    except Exception:   # an unreadable URL is refused, never quoted
        return None
    return hosts or None


def _bare(host: str) -> str:
    name = host[len(_SRV):] if host.startswith(_SRV) else host
    return name.strip().strip("[]").rstrip(".").lower()


def _loopback_address(text: str) -> bool:
    """A loopback address. A zone id (``%eth0``) names the interface the
    address is reached through and says nothing about where it leads, so the
    address is judged without it: a link-local address is another machine's
    as easily as this one's, and is not loopback."""
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or bool(mapped and mapped.is_loopback)


def _loopback(host: str) -> bool:
    """A host on this machine: a socket path, a localhost name, a loopback
    address, or (never for a seed list) a name that resolves only to one."""
    name = _bare(host)
    if not name:
        return False
    if name.startswith("/") or name.endswith(".sock"):
        return True
    if name in ("localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback") or name.endswith(".localhost"):
        return True
    if _loopback_address(name):
        return True
    if host.startswith(_SRV):
        return False
    try:
        resolved = socket.getaddrinfo(name, None)
    except (OSError, UnicodeError):
        return False
    return bool(resolved) and all(_loopback_address(info[4][0]) for info in resolved)


def _production_cluster(host: str) -> bool:
    name = _bare(host)
    return name.startswith(PRODUCTION_HOST_PREFIX) and len(name) > len(PRODUCTION_HOST_PREFIX)


def production_database_name(name: str) -> bool:
    """Lock one's rule for a database name: one of production's names, or any
    name that says "prod". The one predicate, asked of ``DB_NAME`` and of
    every database the server holds."""
    lowered = name.strip().lower()
    return lowered in PRODUCTION_DATABASES or "prod" in lowered


def production_refusal(env: Mapping[str, str]) -> Optional[str]:
    """Lock one. A reason to refuse because this is production, or None.

    Any one of these refuses: the environment is named production, the
    database is one of production's names or says "prod", a host is on the
    production cluster, or a live payment key is present.
    """
    if _clean(env, "APP_ENV").lower() in ("production", "prod"):
        return "APP_ENV names production"
    if production_database_name(_clean(env, "DB_NAME")):
        return "DB_NAME names a production database"
    hosts = _hosts(_clean(env, "MONGO_URL"))
    if hosts and any(_production_cluster(host) for host in hosts):
        return "MONGO_URL names the production cluster"
    if _clean(env, "STRIPE_API_KEY").lower().startswith(_LIVE_KEY_PREFIXES):
        return "STRIPE_API_KEY is a live key"
    return None


def second_lock_refusal(env: Mapping[str, str]) -> Optional[str]:
    """Lock two. A reason to refuse because the second setting is absent or
    does not fit, or None.

    ``SAMPLE_BARN_DATABASE`` must be set and must name the same database as
    ``DB_NAME``, so the target is named twice. That database must then be one
    of the only two places a sample barn may live: the staging database on a
    remote host, or any database on a MongoDB on this machine.

    This is the one place the second lock is decided: changing what it asks
    for changes this function and nothing else.
    """
    named = _clean(env, SECOND_SETTING)
    if not named:
        return f"{SECOND_SETTING} is not set"
    database = _clean(env, "DB_NAME")
    if not database:
        return "DB_NAME is not set"
    if named != database:
        return f"{SECOND_SETTING} does not name the same database as DB_NAME"
    url = _clean(env, "MONGO_URL")
    if not url:
        return "MONGO_URL is not set"
    hosts = _hosts(url)
    if not hosts:
        return "MONGO_URL could not be read"
    if all(_loopback(host) for host in hosts):
        return None
    if any(_loopback(host) for host in hosts):
        return "MONGO_URL mixes this machine with another host"
    if database != STAGING_DATABASE:
        return "DB_NAME is not the staging database, and MongoDB is not on this machine"
    return None


def refusal(env: Mapping[str, str]) -> Optional[str]:
    """Both locks. The first reason to refuse, or None when both pass."""
    return production_refusal(env) or second_lock_refusal(env)


# ---- the locks, asked again of the server ----------------------------------------------------------------------

_UNREADABLE = "the server's database names could not be read"


def _names(names: Any) -> Optional[list]:
    """The server's database names as a list of text, or None when what was
    handed over is not one."""
    if names is None or isinstance(names, (str, bytes)):
        return None
    try:
        listed = list(names)
    except TypeError:
        return None
    return listed if all(isinstance(name, str) for name in listed) else None


def server_production_refusal(names: Any) -> Optional[str]:
    """Lock one, asked of the server. ``names`` are the databases the
    connected user may see. A server that holds a production database is
    production, whatever the environment called it."""
    listed = _names(names)
    if listed is None:
        return _UNREADABLE
    if any(production_database_name(name) for name in listed):
        return "the server holds a production database"
    return None


def server_target_refusal(env: Mapping[str, str], names: Any) -> Optional[str]:
    """Lock two, asked of the server. When any host is not on this machine,
    the target database must already be among ``names``: the seed never
    creates a database on a remote server."""
    listed = _names(names)
    if listed is None:
        return _UNREADABLE
    hosts = _hosts(_clean(env, "MONGO_URL"))
    if hosts and all(_loopback(host) for host in hosts):
        return None
    if _clean(env, "DB_NAME") not in listed:
        return "the target database does not exist on the remote server"
    return None


class Refused(RuntimeError):
    """Raised before anything is written: by the environment's locks before
    anything is imported from the app or connected, by the server's after
    connecting."""


def require_unlocked(env: Mapping[str, str]) -> None:
    reason = refusal(env)
    if reason:
        raise Refused(reason)


def require_server_unlocked(env: Mapping[str, str], names: Any) -> None:
    """Both locks again, of the server: ``names`` are the databases the
    connected user may see, or None when they could not be read. Called
    after connecting and before the first write."""
    reason = server_production_refusal(names) or server_target_refusal(env, names)
    if reason:
        raise Refused(reason)


def require_same_database(env: Mapping[str, str], connected_name: str) -> None:
    """The database the app connected to is the one the locks passed."""
    if connected_name != _clean(env, "DB_NAME"):
        raise Refused("the connected database is not the one the locks checked")
