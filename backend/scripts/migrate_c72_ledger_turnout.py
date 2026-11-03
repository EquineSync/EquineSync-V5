"""C72 switch-on: move the Care Ledger's pre-switch copies of a horse's turnout group and stall to the horse record
(lead, 3 Nov 2026; core.care_ledger_turnout.migrate_ledger_copies says exactly what each case does).

With C72 (FACILITY_FEATURES=turnout_plans,trainer_authority) on, the ledger shows only the horse record's values, so
a copy left behind is never seen again. It is on the C72 switch-on checklist as a blocker, in this order, per
environment, with C72 off and this code deployed:
  1. a dry run (any time before);
  2. --apply immediately before C72 is switched on (until the switch the C72-off ledger shows no stall or turnout
     group for a migrated horse, and a save there writes a new copy);
  3. --apply again immediately after, for any copy a save wrote in between.
On production the founder approves the --apply. Never deploy this code where C72 is already on before the migration
has run there: a save with C72 on replaces the section, and an unmigrated copy is lost.

Dry run by default: it counts and writes nothing. --apply writes, guarded on every value read, with one audit row
per field taken and one owner notice per horse; a run that stopped part-way is finished by the next, and a path dealt
with once is never taken again. Prints counts only: no ids, names, values, hosts or connection strings (an error is
printed by its type alone).

It refuses anything but the environment named twice: --environment and --database must both match the connection.
staging and production are each one pinned database on a non-loopback host; local must be a loopback MongoDB. Every
--apply outside local needs HEAD on release/production with a clean tree (SR-04); --allow-unpromoted waives that for
staging only (staging tracks main).

    cd backend && python -m scripts.migrate_c72_ledger_turnout --environment staging --database <DB_NAME>
    cd backend && python -m scripts.migrate_c72_ledger_turnout --environment staging --database <DB_NAME> --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

STAGING_DB = "equinesync_gate_d_app_development"   # the staging API's database (scripts/apg_staging_operator_verify)
# The production API's database (lead, 3 Nov 2026). The production run itself waits for the founder's approval.
PRODUCTION_DB = "equinesync_production"


SRV = "srv:"   # a DNS seed list's host, judged by its name alone (never looked up here)
# The production cluster's host prefix: the same check the read-only production scripts make (for a seed list, the
# seed list's name). Any other host with the production database name is a copy, never the production run's target.
PRODUCTION_HOST_PREFIX = "esproduction."


def _loopback_address(text: str) -> bool:
    import ipaddress
    if "%" in text:   # a zone id names an interface on this machine (fe80::1%lo0)
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or address.is_link_local or \
        bool(getattr(address, "ipv4_mapped", None) and (address.ipv4_mapped.is_loopback or address.ipv4_mapped.is_unspecified))


def _loopback(host: str) -> bool:
    """A host on this machine: a socket path, a localhost name, a loopback or unspecified address, or (not for a
    seed list) a name that resolves to one. A local restore of a production backup keeps its database name, so the
    name alone never decides."""
    srv = host.startswith(SRV)
    name = host[len(SRV):] if srv else host
    name = name.strip().strip("[]").rstrip(".").lower()
    if not name or name.startswith("/") or name.endswith(".sock"):
        return True
    if name in ("localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback") or name.endswith(".localhost"):
        return True
    if _loopback_address(name):
        return True
    if srv:
        return False
    import socket
    try:
        resolved = socket.getaddrinfo(name, None)
    except (OSError, UnicodeError):
        return False   # unresolvable here: it cannot be reached either, and the run stops at its connection
    return any(_loopback_address(info[4][0]) for info in resolved)


def _production_cluster(host: str) -> bool:
    name = host[len(SRV):] if host.startswith(SRV) else host
    name = name.strip().strip("[]").rstrip(".").lower()
    return name.startswith(PRODUCTION_HOST_PREFIX) and len(name) > len(PRODUCTION_HOST_PREFIX)


def _hosts(url: str) -> Optional[set]:
    if url.startswith("mongodb+srv://"):
        rest = url[len("mongodb+srv://"):]
        host = rest.split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host   # a port, which a seed list never has
        return {SRV + host} if host else None
    from pymongo.uri_parser import parse_uri
    try:
        return {h for h, _ in parse_uri(url)["nodelist"]}
    except Exception:
        return None


def refusal(environment: str, database: str, env: Mapping[str, str]) -> Optional[str]:
    """A reason to refuse, or None. Never echoes the connection string."""
    url, connected = env.get("MONGO_URL") or "", env.get("DB_NAME") or ""
    if not url or not connected:
        return "MONGO_URL and DB_NAME must both be set"
    if database != connected:
        return "--database does not match DB_NAME"
    hosts = _hosts(url)
    if not hosts:
        return "MONGO_URL could not be read"
    if environment == "local":
        return None if all(_loopback(h) for h in hosts) else "local runs need a loopback MongoDB"
    if any(_loopback(h) for h in hosts):
        return f"{environment} runs never use a loopback MongoDB"
    if environment == "staging" and connected != STAGING_DB:
        return "DB_NAME is not the staging database"
    if environment == "production" and connected != PRODUCTION_DB:
        return "DB_NAME is not the production database"
    if environment == "production" and not all(_production_cluster(h) for h in hosts):
        return "production runs only on the production cluster"
    return None


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--environment", required=True, choices=("local", "staging", "production"))
    ap.add_argument("--database", required=True, help="The DB_NAME this run is meant for; must match DB_NAME.")
    ap.add_argument("--apply", action="store_true", help="Write (default is a dry run).")
    ap.add_argument("--allow-unpromoted", action="store_true",
                    help="Staging only: --apply from a tree that is not on release/production (SR-04 otherwise refuses).")
    args = ap.parse_args()
    refuse = refusal(args.environment, args.database, os.environ)
    if refuse is None and args.allow_unpromoted and args.environment != "staging":
        refuse = "--allow-unpromoted is for staging only"
    if refuse is None and args.apply and args.environment != "local" and not args.allow_unpromoted:
        from scripts.backfill_trainer_package_pricing import promoted_tree_problem
        sr04 = promoted_tree_problem()
        refuse = f"SR-04: {sr04}" if sr04 else None
    if refuse:
        print(f"REFUSED: {refuse}")
        sys.exit(3)
    try:
        from core.db import db
        from core.care_ledger_turnout import migrate_ledger_copies
        counts = await migrate_ledger_copies(db, apply=args.apply)
    except Exception as ex:   # a driver error can quote stored values or hosts: its type only
        print(f"STOPPED: {type(ex).__name__}. Nothing more was written; a re-run finishes what this one started.")
        sys.exit(4)
    print(json.dumps(counts, indent=2, sort_keys=True))
    print(f"{'Applied' if args.apply else 'Dry run'} on {args.environment}: {counts['rows']} ledger(s) with a copy; "
          f"{counts['taken']} taken ({counts['horses_with_a_take']} horse(s), {counts['horses_told']} told), "
          f"{counts['same']} equal dropped, {counts['noted']} kept as a note, {counts['moved_noted']} moved horse(s)' "
          f"copies kept as a note, {counts['other_barn']} from another barn "
          f"dropped, {counts['dealt_with_before']} dealt with before, {counts['odd_value']} odd values left, "
          f"{counts['no_horse']} with no horse, {counts['no_barn']} horse(s) with no barn, "
          f"{counts['changed_since_read'] + counts['copy_changed_after_take']} changed since read, "
          f"{counts['notices_failed']} notice(s) to retry."
          + ("" if args.apply else " Re-run with --apply to write."))


if __name__ == "__main__":
    asyncio.run(_main())
