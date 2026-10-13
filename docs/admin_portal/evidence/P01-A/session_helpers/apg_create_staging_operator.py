"""Create ONE staging operator user on the Gate D app-development database (then promote it separately).

Reads MONGO_URL, DB_NAME, OPERATOR_EMAIL and OPERATOR_PASSWORD from the environment; prints only the new
user id. Refuses any database other than the Gate D app-development one, and refuses if the email exists.
No mail is sent (direct insert, email marked verified). Writes one audit_log row for the creation.
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

EXPECTED_DB = "equinesync_gate_d_app_development"


async def main() -> int:
    import bcrypt
    from motor.motor_asyncio import AsyncIOMotorClient

    db_name = os.environ.get("DB_NAME", "")
    if db_name != EXPECTED_DB:
        print(f"refused: DB_NAME is not {EXPECTED_DB}", file=sys.stderr)
        return 2
    email = os.environ["OPERATOR_EMAIL"].strip().lower()
    password = os.environ["OPERATOR_PASSWORD"]
    if len(password) < 16:
        print("refused: operator password missing or too short", file=sys.stderr)
        return 2
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=8000)
    try:
        db = client[db_name]
        if await db.users.count_documents({"email": email}):
            print(f"refused: a user with {email} already exists (nothing changed)", file=sys.stderr)
            return 3
        now = datetime.now(timezone.utc).isoformat()
        uid = str(uuid.uuid4())
        await db.users.insert_one({
            "id": uid, "email": email, "full_name": "APG Staging Operator", "role": "horse_owner",
            "role_status": "active", "account_status": "active", "email_verified": True,
            "barn_id": f"apg-staging-operator-{uid[:8]}", "workspace": "private", "minor_status": "adult",
            "mfa_enabled": False, "session_version": 0, "created_at": now,
            "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
            "population": "internal_staff", "created_by_seed": "apg_staging_operator",
            "signup_source": "apg_staging_operator_cli",
        })
        await db.audit_log.insert_one({
            "id": str(uuid.uuid4()), "ts": now, "action": "admin.staging_operator.created",
            "actor_email": "(cli)", "actor_role": "(cli)", "resource_type": "user", "resource_id": uid,
            "outcome": "success",
            "metadata": {"target_email": email, "purpose": "APG P01-A staging specimens operator",
                         "database": db_name},
        })
        print(uid)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
