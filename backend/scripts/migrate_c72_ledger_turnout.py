"""C72 switch-on: move the Care Ledger's pre-switch copies of a horse's turnout group and stall to the horse record
(lead, 3 Nov 2026; core.care_ledger_turnout.migrate_ledger_copies says exactly what each case does).

Run it in an environment before C72 (FACILITY_FEATURES=turnout_plans,trainer_authority) is switched on there: with
C72 on the ledger shows only the horse record's values, so a copy left behind is never seen again. It is on the C72
switch-on checklist as a blocker: dry run first; on production the founder approves the --apply.

Dry run by default: it counts and writes nothing. --apply writes, guarded on every value read, with one audit row
per field taken and one owner notice per horse. Running it again finds nothing to do. Prints counts only: no ids,
names, values or connection strings.

It refuses anything but the environment named twice: --environment and --database must both match the connection.
staging is its one known database; local must be a loopback MongoDB; production --apply needs HEAD on
release/production with a clean tree (SR-04).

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
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def refusal(environment: str, database: str, env: Mapping[str, str]) -> Optional[str]:
    """A reason to refuse, or None. Never echoes the connection string."""
    url, connected = env.get("MONGO_URL") or "", env.get("DB_NAME") or ""
    if not url or not connected:
        return "MONGO_URL and DB_NAME must both be set"
    if database != connected:
        return "--database does not match DB_NAME"
    if environment == "staging" and connected != STAGING_DB:
        return "DB_NAME is not the staging database"
    if environment == "production" and connected == STAGING_DB:
        return "DB_NAME is the staging database"
    if environment == "local":
        if url.startswith("mongodb+srv://"):   # a DNS seed list is never a loopback MongoDB (and is not looked up)
            return "local runs need a loopback MongoDB"
        from pymongo.uri_parser import parse_uri
        try:
            hosts = {h for h, _ in parse_uri(url)["nodelist"]}
        except Exception:
            return "MONGO_URL could not be read"
        if not hosts or not hosts <= LOOPBACK:
            return "local runs need a loopback MongoDB"
    return None


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--environment", required=True, choices=("local", "staging", "production"))
    ap.add_argument("--database", required=True, help="The DB_NAME this run is meant for; must match DB_NAME.")
    ap.add_argument("--apply", action="store_true", help="Write (default is a dry run).")
    args = ap.parse_args()
    refuse = refusal(args.environment, args.database, os.environ)
    if refuse is None and args.apply and args.environment == "production":
        from scripts.backfill_trainer_package_pricing import promoted_tree_problem
        sr04 = promoted_tree_problem()
        refuse = f"SR-04: {sr04}" if sr04 else None
    if refuse:
        print(f"REFUSED: {refuse}")
        sys.exit(3)
    from core.db import db
    from core.care_ledger_turnout import migrate_ledger_copies

    counts = await migrate_ledger_copies(db, apply=args.apply)
    print(json.dumps(counts, indent=2, sort_keys=True))
    print(f"{'Applied' if args.apply else 'Dry run'} on {args.environment}: {counts['taken']} taken, "
          f"{counts['same']} equal dropped, {counts['noted']} kept as a note, {counts['other_barn']} from another barn "
          f"dropped, {counts['changed_since_read']} changed since read."
          + ("" if args.apply else " Re-run with --apply to write."))


if __name__ == "__main__":
    asyncio.run(_main())
