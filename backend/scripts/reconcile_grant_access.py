#!/usr/bin/env python3
"""
reconcile_grant_access.py — operator check and repair for FF-04-R009 grants.

Reports, and with --apply repairs, three things:

1. Horse lessee ids that no active, unexpired lease supports. Before the
   grant_type fix, a revoked lessee who also held a ledger viewing grant on
   the same horse kept lessee access; a retried revoke now answers 409.
2. Open grants of accounts that have ENDED (deleted or disabled), for
   example where a deletion step failed (users carrying
   deletion_cleanup_incomplete) or an account was disabled: horse grants
   (leases, ledger viewers) given or received, staff grants received, and
   lesson cover and billing-program grants given. Suspended accounts are not
   touched (founder decision, 25 Oct 2026).
3. Gmail inbox connections (FF-05-R009) of deleted accounts that still hold
   a token or were never marked revoked, where the deletion step failed.

Read-only unless --apply. --apply needs --reason and, on production,
--allow-prod. Each repair is logged; grant revocations go through each
module's own revoke, so the horse access lists and audit trail stay exact.

Usage:
  MONGO_URL=... DB_NAME=... python backend/scripts/reconcile_grant_access.py \
      [--apply --reason "why" [--allow-prod]]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_SHELL_DB_NAME = os.environ.get("DB_NAME")
load_dotenv(ROOT / ".env")


def _default_database(client):
    """The database the connection string names, or None when it names none.

    PyMongo raises ConfigurationError (not None) when the URI has no database
    and no default is given, which crashed this script against staging.
    """
    from pymongo.errors import ConfigurationError
    try:
        return client.get_default_database()
    except ConfigurationError:
        return None


def _parse_args(argv=None):
    p = argparse.ArgumentParser(description="Check and repair grant access projections (FF-04-R009) and finish Gmail revokes of deleted accounts (FF-05-R009).")
    p.add_argument("--apply", action="store_true", help="Write the repairs. Without it nothing is written.")
    p.add_argument("--reason", help="Required with --apply; recorded in the audit entry.")
    p.add_argument("--allow-prod", action="store_true", help="Required with --apply when APP_ENV is production.")
    return p.parse_args(argv)


async def run(db, *, apply: bool, reason: str | None = None, out=print) -> dict:
    from core import audit, leasee_grants
    from core.account_lifecycle import (HoldsUnreadable, end_horse_grants_of_ended_accounts,
                                        end_staff_grants_of_ended_accounts, end_trainer_grants_of_ended_accounts,
                                        revoke_gmail_of_deleted_accounts)

    async def gmail_step(*, apply: bool) -> dict:
        """The Gmail step reads legal holds (21f). When they can't be read it revokes nothing (fail closed) and says
        so, rather than stopping the script with a traceback (CodeRabbit on #1492)."""
        try:
            return await revoke_gmail_of_deleted_accounts(db, apply=apply)
        except HoldsUnreadable:
            out("Gmail connections of deleted accounts: NOT checked. The legal holds could not be read, so none was "
                "revoked. Run the script again.")
            return {"open_connections": None, "revoked": 0, "failed": 0, "holds_unreadable": True}

    stale = await leasee_grants.stale_lessee_entries(db)
    out(f"stale lessee entries: {sum(len(s['unsupported_lessee_user_ids']) for s in stale)} on {len(stale)} horse(s)")
    for entry in stale:
        out(f"  horse {entry['horse_id']}: {', '.join(entry['unsupported_lessee_user_ids'])}")
    sweep = await end_horse_grants_of_ended_accounts(db, apply=False)
    out(f"open horse grants of ended accounts: {sweep['open_grants']} ({sweep['ended_accounts']} ended account(s))")
    staff = await end_staff_grants_of_ended_accounts(db, apply=False)
    out(f"open staff grants of ended accounts: {staff['open_grants']} ({staff['ended_accounts']} ended account(s))")
    trainer = await end_trainer_grants_of_ended_accounts(db, apply=False)
    out(f"open trainer grants of ended accounts: {trainer['open_grants']} ({trainer['ended_accounts']} ended account(s))")
    gmail = await gmail_step(apply=False)
    if not gmail.get("holds_unreadable"):
        out(f"unrevoked Gmail connections of deleted accounts: {gmail['open_connections']}")
    if not apply:
        out("DRY RUN: nothing written.")
        return {"stale": stale, "ended": sweep, "staff": staff, "trainer": trainer, "gmail": gmail, "repaired": 0, "revoked": 0}
    actor = {"id": None, "full_name": "EquineSync operator", "role": "system"}
    repaired = 0
    for entry in stale:
        for user_id in entry["unsupported_lessee_user_ids"]:
            if await leasee_grants.repair_lessee_entry(db, entry["horse_id"], user_id):
                repaired += 1
                out(f"  removed lessee {user_id} from horse {entry['horse_id']}")
    revoked = (await end_horse_grants_of_ended_accounts(db, actor=actor, apply=True))["revoked"]
    revoked += (await end_staff_grants_of_ended_accounts(db, apply=True))["revoked"]
    revoked += (await end_trainer_grants_of_ended_accounts(db, apply=True))["revoked"]
    gmail = await gmail_step(apply=True)
    # The row goes to the database this run repairs, not through the app's global client (G-055).
    await audit.record(action="grant_access.reconciled", user=actor, resource_type="horse_access_grant", _db=db,
                       resource_id="reconciliation", metadata={"reason": reason, "lessee_entries_removed": repaired,
                                                               "grants_revoked": revoked,
                                                               "gmail_connections_revoked": gmail["revoked"],
                                                               "gmail_connections_failed": gmail["failed"],
                                                               "gmail_holds_unreadable": bool(gmail.get("holds_unreadable"))})
    out(f"APPLIED: {repaired} lessee entr{'y' if repaired == 1 else 'ies'} removed, {revoked} grant(s) revoked, "
        f"{gmail['revoked']} Gmail connection(s) revoked"
        + (f", {gmail['failed']} Gmail connection(s) failed (see the log)." if gmail["failed"] else "."))
    return {"stale": stale, "ended": sweep, "staff": staff, "trainer": trainer, "gmail": gmail, "repaired": repaired, "revoked": revoked}


async def _main():
    args = _parse_args()
    if args.apply and not (args.reason or "").strip():
        print("ERROR: --apply needs --reason.", file=sys.stderr)
        sys.exit(2)
    if (args.apply and (os.environ.get("APP_ENV") or "").strip().lower() in ("production", "prod")
            and not args.allow_prod):
        print("ERROR: APP_ENV is production. Pass --allow-prod to write, or omit --apply to preview.", file=sys.stderr)
        sys.exit(2)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    url_db = _default_database(client)
    db_name = _SHELL_DB_NAME or (url_db.name if url_db is not None else None) or os.environ.get("DB_NAME") or "equinesync"
    print(f"database: {db_name}")
    if os.environ.get("DB_NAME"):
        # core.db, first imported inside run(), names the app client's database from DB_NAME, and each grant's own
        # revoke writes its audit row through that client: it is the database this run repairs (G-055).
        os.environ["DB_NAME"] = db_name
    try:
        result = await run(client[db_name], apply=args.apply, reason=args.reason)
    finally:
        client.close()
    if result["gmail"].get("holds_unreadable"):
        sys.exit(1)   # the Gmail step did not run: an operator must run it again


if __name__ == "__main__":
    asyncio.run(_main())
