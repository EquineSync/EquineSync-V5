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

Staging runs with ``APP_ENV=production`` on its own service
(``core/facility_features.py``), so the environment name cannot tell the two
apart for a deployed service. This script is run by an operator from a shell,
against a database named by ``MONGO_URL`` and ``DB_NAME``: what it must never
touch is the production *database*, so the locks read the connection as well
as the environment name. A refusal never echoes a connection string or any
other value.

Nothing here imports from the app.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Mapping, Optional, Set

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
PRODUCTION_DATABASES = frozenset({"equinesync_production", "equinesync", "equinesync_app"})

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
    if "%" in text:   # a zone id names an interface on this machine
        return True
    try:
        address = ipaddress.ip_address(text)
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


def production_refusal(env: Mapping[str, str]) -> Optional[str]:
    """Lock one. A reason to refuse because this is production, or None.

    Any one of these refuses: the environment is named production, the
    database is one of production's names or says "prod", a host is on the
    production cluster, or a live payment key is present.
    """
    if _clean(env, "APP_ENV").lower() in ("production", "prod"):
        return "APP_ENV names production"
    database = _clean(env, "DB_NAME").lower()
    if database in PRODUCTION_DATABASES or "prod" in database:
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


class Refused(RuntimeError):
    """Raised before anything is imported from the app, connected or written."""


def require_unlocked(env: Mapping[str, str]) -> None:
    reason = refusal(env)
    if reason:
        raise Refused(reason)


def require_same_database(env: Mapping[str, str], connected_name: str) -> None:
    """The database the app connected to is the one the locks passed."""
    if connected_name != _clean(env, "DB_NAME"):
        raise Refused("the connected database is not the one the locks checked")
