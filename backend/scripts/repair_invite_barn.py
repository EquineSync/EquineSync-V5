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


async def _main(*, _protect_basis=None):
    """One explicit repair attempt; the CLI has no protection/activation switch.

    _protect_basis is a trusted, separately reviewed integration dependency,
    never request/CLI input. Its successful return alone cannot certify source
    protection. No production implementation is bound here: a would-repair
    stays closed until the invite and both barn-source/absence contracts exist.
    """
    from copy import deepcopy
    from types import MappingProxyType
    from bson import ObjectId
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from core.account_memberships import _principal_transaction, witness_membership_change

    args = _parse_args()
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ.get("DB_NAME") or "equinesync"]
    audit_id = None
    commit_started = False
    abort_started = False
    try:
        async with await client.start_session() as session:
            session.start_transaction(read_concern=ReadConcern("snapshot"),
                                      write_concern=WriteConcern("majority"))
            transaction = _principal_transaction(db, session)

            def check_attempt():
                if _principal_transaction(db, session) != transaction:
                    raise RuntimeError("The repair transaction changed; keep this repair held.")

            async def one(collection, query, fields, *, optional=False):
                check_attempt()
                rows = await db[collection].find(query, {field: 1 for field in fields},
                                                session=session).limit(2).to_list(length=2)
                check_attempt()
                if not rows and optional:
                    return None
                if len(rows) != 1 or rows[0].get("_id") is None:
                    print("ERROR: the repair source is missing or ambiguous; nothing was applied.", file=sys.stderr)
                    raise SystemExit(3)
                return rows[0]

            class BarnRead:
                # Only adapt the existing helper's two fixed collection reads.
                # Preserve its lookup/merge/projection semantics, including _id
                # exclusion. This does NOT certify either source or absence.
                def __init__(self, collection):
                    self.collection = collection

                async def find_one(self, *args, **kwargs):
                    check_attempt()
                    row = await self.collection.find_one(*args, **kwargs, session=session)
                    check_attempt()
                    return row

            class BarnView:
                barns = BarnRead(db.barns)
                barn = BarnRead(db.barn)

            def preimage(row, fields):
                terms = [{"_id": {"$eq": row["_id"]}}]
                for field in fields:
                    value = {"$exists": field in row}
                    if field in row:
                        value["$eq"] = row[field]
                    terms.append({field: value})
                return {"$and": terms}

            async def change(collection, row, fields, now, target_barn):
                check_attempt()
                result = await db[collection].update_one(
                    preimage(row, fields), {"$set": {"barn_id": target_barn, "updated_at": now}},
                    upsert=False, session=session,
                )
                check_attempt()
                if result.acknowledged is not True or result.matched_count != 1:
                    raise RuntimeError("The repair source changed; abort this repair.")

            try:
                inv = await one("invites", {"id": {"$eq": args.invite_id}},
                    ("_id", "id", "status", "barn_id", "accepted_user_id", "accepted_membership_id", "accepted_at"))
                if inv.get("status") != "accepted" or any(
                    type(inv.get(key)) is not str or not inv[key]
                    for key in ("id", "accepted_user_id", "accepted_membership_id")
                ):
                    print("ERROR: invite is not a valid accepted invite", file=sys.stderr)
                    raise SystemExit(3)
                target_barn = inv.get("barn_id")
                if type(target_barn) is not str or not target_barn:
                    print("ERROR: the invite's barn is unavailable; nothing changed", file=sys.stderr)
                    raise SystemExit(4)
                barn = await find_barn_doc(BarnView(), target_barn, {"_id": 0, "id": 1})
                check_attempt()
                if not barn or barn.get("id") != target_barn:
                    print("ERROR: the invite's barn exists in neither barn collection; nothing changed", file=sys.stderr)
                    raise SystemExit(4)
                user = await one("users", {"id": {"$eq": inv["accepted_user_id"]}},
                                 ("_id", "id", "email", "barn_id", "updated_at"))
                membership = await one(MEMBERSHIP_COLLECTION,
                    {"id": {"$eq": inv["accepted_membership_id"]}},
                    ("_id", "id", "user_id", "barn_id", "updated_at"))
                if (user.get("id") != inv["accepted_user_id"]
                        or membership.get("id") != inv["accepted_membership_id"]
                        or membership.get("user_id") != user["id"]):
                    raise RuntimeError("The accepted user and membership owner disagree; keep this repair held.")
                progress = await one("onboarding_progress", {"user_id": {"$eq": user["id"]}},
                                     ("_id", "user_id", "barn_id", "updated_at"), optional=True)
                before = {"user": user.get("barn_id"), "membership": membership.get("barn_id"),
                          "onboarding_progress": (progress or {}).get("barn_id")}
                print(f"BEFORE: user={user['id']} email={user.get('email')} invite_barn={target_barn} "
                      f"user.barn_id={before['user']!r} membership.barn_id={before['membership']!r} "
                      f"onboarding_progress.barn_id={before['onboarding_progress']!r}")
                if (before["user"] == target_barn and before["membership"] == target_barn
                        and (progress is None or before["onboarding_progress"] == target_barn)):
                    abort_started = True
                    await session.abort_transaction()
                    print("OK — already bound to the invite's barn; nothing to do")
                    return
                if not callable(_protect_basis):
                    raise RuntimeError("Invite/target-barn protection is unbound; keep this repair held.")
                # Immutable input copy, not proof. The external contract must
                # protect exact accepted bindings and the real barns/barn rows
                # and relevant absences, not merely this merged logical result.
                basis = MappingProxyType({
                    "invite": MappingProxyType(deepcopy(inv)),
                    "target_barn_id": target_barn,
                    "barn_lookup": MappingProxyType(deepcopy(barn)),
                    "user_physical_id": deepcopy(user["_id"]),
                    "membership_physical_id": deepcopy(membership["_id"]),
                    "onboarding_physical_id": deepcopy(progress["_id"]) if progress is not None else None,
                })
                await _protect_basis(db=db, session=session, basis=basis)
                check_attempt()
                await witness_membership_change(db, user_ids=[user["id"]], session=session)
                check_attempt()
                now = datetime.now(timezone.utc).isoformat()
                audit_id = ObjectId()  # Existing audit row identity; no new receipt schema.
                await change("users", user, ("id", "barn_id", "updated_at"), now, target_barn)
                await change(MEMBERSHIP_COLLECTION, membership,
                             ("id", "user_id", "barn_id", "updated_at"), now, target_barn)
                if progress is not None:
                    await change("onboarding_progress", progress,
                                 ("user_id", "barn_id", "updated_at"), now, target_barn)
                audit = await db.audit_log.insert_one({
                    "_id": audit_id, "ts": now, "action": "admin.invite.barn_repaired",
                    "actor_email": "(cli)", "actor_role": "(cli)", "resource_type": "invite",
                    "resource_id": inv["id"], "outcome": "success",
                    "metadata": {"user_id": user["id"], "membership_id": membership["id"],
                                 "invite_barn": target_barn, "before": before, "finding": "F-25-2"},
                }, session=session)
                check_attempt()
                if audit.acknowledged is not True or audit.inserted_id != audit_id:
                    raise RuntimeError("The repair audit was not acknowledged; abort this repair.")
                commit_started = True
                # Exactly one explicit API call; do not use with_transaction or
                # infer a number of network attempts from the driver API call.
                await session.commit_transaction()
                if session.in_transaction is not False:
                    raise RuntimeError("The repair commit acknowledgement is uncertain.")
            except BaseException:
                if commit_started:
                    print(f"UNKNOWN: repair commit not confirmed; audit_log._id={audit_id}. "
                          "Do not retry automatically; canonical outcome readback is required.", file=sys.stderr)
                elif abort_started:
                    print(f"UNKNOWN: repair abort not confirmed; audit_log._id={audit_id}. "
                          "Do not retry automatically.", file=sys.stderr)
                else:
                    try:
                        abort_started = True
                        await session.abort_transaction()
                    except BaseException:
                        print(f"UNKNOWN: repair abort not confirmed; audit_log._id={audit_id}. "
                              "Do not retry automatically.", file=sys.stderr)
                    else:
                        print("ERROR: repair stopped before commit; abort acknowledged; no success reported.",
                              file=sys.stderr)
                raise
            print(f"AFTER:  user={user['id']} user.barn_id={target_barn!r} "
                  f"membership.barn_id={target_barn!r} "
                  f"onboarding_progress.barn_id={target_barn if progress is not None else None!r}")
            print("OK — audit_log entry written: admin.invite.barn_repaired")
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(_main())
