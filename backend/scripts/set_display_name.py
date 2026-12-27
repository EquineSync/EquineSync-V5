"""Set a user's display name from the command line, audited.

Directive 24 finding F-24-2 (25 Sep 2026): the seeded cutover-day account kept
the display name "Platform Admin" after its role became read_only_auditor, so
the holders page read as though a platform_admin still existed. No route
renames another user, so this script is the only path, and it writes an audit
row like scripts/bootstrap_platform_admin.py.

    python -m scripts.set_display_name --email uat.platform@equine-sync.com --full-name "UAT Auditor"

Refuses an empty name or one over 80 characters; prints BEFORE and AFTER with
the password hash and every secret field excluded.

Refuses a student's or rider's login unless the person is known to be an adult:
its name is copied from the student profile the barn keeps, and no route lets
anyone edit either, so changing it here would leave the two different.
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
load_dotenv(ROOT / ".env")

from core.helpers import USER_SECRET_FIELDS  # noqa: E402
from core.minor_communication import account_minor_status  # noqa: E402
from core.minor_safety import MINOR_STATUS_ADULT  # noqa: E402
from core.tenancy import resolve_barn_id  # noqa: E402

MAX_LEN = 80


def _parse_args():
    p = argparse.ArgumentParser(description="Set a user's display name, audited.")
    p.add_argument("--email", required=True, help="Target user's email address (case-insensitive).")
    p.add_argument("--full-name", required=True, help="The new display name (1 to 80 characters).")
    return p.parse_args()


def validate_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if not name or len(name) > MAX_LEN:
        raise ValueError(f"display name must be 1 to {MAX_LEN} characters")
    return name


async def _main():
    args = _parse_args()
    try:
        new_name = validate_name(args.full_name)
    except ValueError as ex:
        print(f"ERROR: {ex}", file=sys.stderr)
        sys.exit(2)

    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ.get("DB_NAME") or "equinesync"]
    email = args.email.strip().lower()
    projection = {field: 0 for field in USER_SECRET_FIELDS}
    user = await db.users.find_one({"email": email}, projection)
    if not user:
        print(f"ERROR: no user found with email={email}", file=sys.stderr)
        sys.exit(3)
    # With no age of its own, no student profile and no rider record, an account counts as an adult's unless it is a
    # rider's: that one's age is unknown, so it is refused.
    if await account_minor_status(db, barn_id=resolve_barn_id(user), user_id=user["id"]) != MINOR_STATUS_ADULT:
        print("ERROR: this is a student's or rider's login and the person isn't known to be an adult. "
              "Nothing was changed.", file=sys.stderr)
        sys.exit(4)
    before = user.get("full_name") or "(none)"
    print(f"BEFORE: user={user.get('id')} email={email} full_name={before!r}")
    now = datetime.now(timezone.utc).isoformat()
    await db.users.update_one({"id": user["id"]}, {"$set": {"full_name": new_name, "updated_at": now}})
    print(f"AFTER:  user={user.get('id')} email={email} full_name={new_name!r}")
    await db.audit_log.insert_one({
        "ts": now,
        "action": "admin.user.display_name.set",
        "actor_email": "(cli)",
        "actor_role": "(cli)",
        "resource_type": "user",
        "resource_id": user["id"],
        "outcome": "success",
        "metadata": {"target_email": email, "previous_full_name": before, "new_full_name": new_name},
    })
    print("OK — audit_log entry written: admin.user.display_name.set")


if __name__ == "__main__":
    asyncio.run(_main())
