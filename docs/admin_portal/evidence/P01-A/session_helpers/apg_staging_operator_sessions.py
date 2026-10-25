"""End sessions for, or inspect, the dedicated Gate D staging operator. Prints JSON without secrets.

Usage (env MONGO_URL, DB_NAME, OPERATOR_EMAIL):
  apg_staging_operator_sessions.py end      -> revoke this account's refresh tokens, bump its session_version,
                                               write one audit row; print counts
  apg_staging_operator_sessions.py inspect  -> print its platform_role and active refresh-token count
Refuses any database other than the Gate D app-development one. Touches only the named account.
"""
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timezone

EXPECTED_DB = "equinesync_gate_d_app_development"


async def main(mode: str) -> int:
    from motor.motor_asyncio import AsyncIOMotorClient

    if os.environ.get("DB_NAME") != EXPECTED_DB:
        print(json.dumps({"refused": f"DB_NAME is not {EXPECTED_DB}"}))
        return 2
    email = os.environ["OPERATOR_EMAIL"].strip().lower()
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=8000)
    try:
        db = client[EXPECTED_DB]
        user = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "platform_role": 1,
                                                            "session_version": 1})
        if not user:
            print(json.dumps({"refused": "operator account not found"}))
            return 3
        uid = user["id"]
        if mode == "end":
            res = await db.refresh_tokens.update_many({"user_id": uid, "revoked": {"$ne": True}},
                                                      {"$set": {"revoked": True}})
            await db.users.update_one({"id": uid}, {"$inc": {"session_version": 1}})
            now = datetime.now(timezone.utc).isoformat()
            await db.audit_log.insert_one({
                "id": str(uuid.uuid4()), "ts": now, "action": "admin.staging_operator.sessions_ended",
                "actor_email": "(cli)", "actor_role": "(cli)", "resource_type": "user", "resource_id": uid,
                "outcome": "success",
                "metadata": {"refresh_tokens_revoked": res.modified_count, "session_version_bumped": True,
                             "reason": "Founder decision 13 Oct 2026: demote the Gate D staging operator"},
            })
            print(json.dumps({"user_id": uid, "refresh_tokens_revoked": res.modified_count,
                              "session_version_bumped": True}))
        else:
            active = await db.refresh_tokens.count_documents({"user_id": uid, "revoked": {"$ne": True}})
            print(json.dumps({"user_id": uid, "platform_role": user.get("platform_role") or None,
                              "active_refresh_tokens": active}))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "inspect")))
