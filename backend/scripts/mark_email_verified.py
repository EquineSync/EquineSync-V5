#!/usr/bin/env python3
"""
mark_email_verified.py — operator action: mark one account's email verified.

Why this exists (21 Sep 2026, Directive 20 Part C): staging runs with the
production settings, so it enforces email verification, but it has no mail
provider key, so no verification link ever leaves it. A fresh signup on
staging can therefore never sign in. The same operator action is the support
answer on production when a verification mail is lost, so it is kept as a
script with the same shape as bootstrap_platform_admin.py: one account, a
BEFORE/AFTER print, an append-only audit entry with the operator's reason,
and a refusal to touch production without --allow-prod.

Usage:
  MONGO_URL=... DB_NAME=... python backend/scripts/mark_email_verified.py \
      --email someone@example.com --reason "why" [--dry-run] [--allow-prod]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# The database name given on the command line wins; then the database named
# in the connection string; the local .env is the last resort. Otherwise a
# staging URL silently pairs with the local database name (seen 21 Sep).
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


def _parse_args():
    p = argparse.ArgumentParser(description="Mark one account's email verified (operator action, audited).")
    p.add_argument("--email", required=True, help="Target user's email (case-insensitive).")
    p.add_argument(
        "--reason", required=True, help="Why the operator is verifying by hand; recorded in the audit entry."
    )
    p.add_argument("--dry-run", action="store_true", help="Print BEFORE and exit without writing.")
    p.add_argument("--allow-prod", action="store_true", help="Required when APP_ENV is production.")
    return p.parse_args()


async def _main():
    args = _parse_args()
    if (
        (os.environ.get("APP_ENV") or "").strip().lower() in ("production", "prod")
        and not args.allow_prod
        and not args.dry_run
    ):
        print("ERROR: APP_ENV is production. Pass --allow-prod to write, or --dry-run to preview.", file=sys.stderr)
        sys.exit(2)
    mongo_url = os.environ["MONGO_URL"]
    client = AsyncIOMotorClient(mongo_url)
    url_db = _default_database(client)
    db_name = (
        _SHELL_DB_NAME or (url_db.name if url_db is not None else None) or os.environ.get("DB_NAME") or "equinesync"
    )
    db = client[db_name]
    print(
        f"database: {db_name} ({'shell' if _SHELL_DB_NAME else 'connection string' if url_db is not None else '.env or default'})"
    )

    email = args.email.strip().lower()
    user = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "email": 1, "role": 1, "email_verified": 1})
    if not user:
        print(f"ERROR: no user found with email={email}", file=sys.stderr)
        sys.exit(3)
    before = user.get("email_verified")
    print(f"BEFORE: user={user['id']} role={user.get('role')} email_verified={before}")
    if args.dry_run:
        print("DRY RUN: nothing written.")
        return
    now = datetime.now(timezone.utc).isoformat()
    await db.users.update_one(
        {"id": user["id"]},
        {
            "$set": {
                "email_verified": True,
                "email_verified_at": now,
                "email_verified_by": "(cli)",
            }
        },
    )
    await db.audit_log.insert_one(
        {
            "ts": now,
            "action": "auth.email_verified.operator",
            "actor_email": "(cli)",
            "actor_role": "(cli)",
            "resource_type": "user",
            "resource_id": user["id"],
            "outcome": "success",
            "metadata": {"target_email": email, "previous_email_verified": before, "reason": args.reason},
        }
    )
    print(f"AFTER:  user={user['id']} email_verified=True")
    print("OK — audit_log entry written: auth.email_verified.operator")


if __name__ == "__main__":
    asyncio.run(_main())
