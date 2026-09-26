"""Re-bind an accepted invite's user and membership to the invite's barn, audited.

F-25-2 (26 Sep 2026): the accept route checked the invite's barn against the
`barn` collection only; a barn that lives in `barns` was not found and the
invitee was bound to the nonexistent `primary` barn. The invite record is the
source of truth: it carries the barn the inviter meant and links to the user
and membership it created. This script moves those two rows (and the user's
onboarding-progress row) to that barn. Idempotent; refuses if the invite's
barn exists in neither collection.

    python -m scripts.repair_invite_barn --invite-id <invite id>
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

from core.account_memberships import MEMBERSHIP_COLLECTION  # noqa: E402
from core.helpers import USER_SECRET_FIELDS  # noqa: E402
from core.tenancy import find_barn_doc  # noqa: E402


def _parse_args():
    p = argparse.ArgumentParser(description="Re-bind an accepted invite's records to the invite's barn.")
    p.add_argument("--invite-id", required=True)
    return p.parse_args()


async def _main():
    args = _parse_args()
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ.get("DB_NAME") or "equinesync"]

    inv = await db.invites.find_one({"id": args.invite_id}, {"_id": 0, "token_hash": 0})
    if not inv:
        print(f"ERROR: no invite with id={args.invite_id}", file=sys.stderr); sys.exit(3)
    if inv.get("status") != "accepted" or not inv.get("accepted_user_id"):
        print(f"ERROR: invite is {inv.get('status')!r}, not an accepted invite", file=sys.stderr); sys.exit(3)
    target_barn = inv.get("barn_id")
    if not target_barn or not await find_barn_doc(db, target_barn, {"_id": 0, "id": 1}):
        print(f"ERROR: the invite's barn {target_barn!r} exists in neither barn collection; nothing changed", file=sys.stderr); sys.exit(4)

    projection = {field: 0 for field in USER_SECRET_FIELDS}
    user = await db.users.find_one({"id": inv["accepted_user_id"]}, projection)
    membership = await db[MEMBERSHIP_COLLECTION].find_one({"id": inv.get("accepted_membership_id")}, {"_id": 0})
    if not user or not membership:
        print("ERROR: the invite's accepted user or membership row is missing; nothing changed", file=sys.stderr); sys.exit(3)
    progress = await db.onboarding_progress.find_one({"user_id": user["id"]}, {"_id": 0, "barn_id": 1})

    before = {"user": user.get("barn_id"), "membership": membership.get("barn_id"), "onboarding_progress": (progress or {}).get("barn_id")}
    print(f"BEFORE: user={user['id']} email={user.get('email')} invite_barn={target_barn} user.barn_id={before['user']!r} "
          f"membership.barn_id={before['membership']!r} onboarding_progress.barn_id={before['onboarding_progress']!r}")
    if all(v == target_barn for v in before.values() if v is not None):
        print("OK — already bound to the invite's barn; nothing to do"); return

    now = datetime.now(timezone.utc).isoformat()
    await db.users.update_one({"id": user["id"]}, {"$set": {"barn_id": target_barn, "updated_at": now}})
    await db[MEMBERSHIP_COLLECTION].update_one({"id": membership["id"]}, {"$set": {"barn_id": target_barn, "updated_at": now}})
    if progress is not None:
        await db.onboarding_progress.update_one({"user_id": user["id"]}, {"$set": {"barn_id": target_barn, "updated_at": now}})
    print(f"AFTER:  user={user['id']} user.barn_id={target_barn!r} membership.barn_id={target_barn!r} "
          f"onboarding_progress.barn_id={target_barn if progress is not None else None!r}")
    await db.audit_log.insert_one({
        "ts": now, "action": "admin.invite.barn_repaired", "actor_email": "(cli)", "actor_role": "(cli)",
        "resource_type": "invite", "resource_id": inv["id"], "outcome": "success",
        "metadata": {"user_id": user["id"], "membership_id": membership["id"], "invite_barn": target_barn, "before": before, "finding": "F-25-2"},
    })
    print("OK — audit_log entry written: admin.invite.barn_repaired")


if __name__ == "__main__":
    asyncio.run(_main())
