"""scripts/reset_platform_mfa.py — operator recovery for a platform-role account
whose authenticator and every vault-held recovery code are gone (P01-D,
Founder decision D-03 (5); the runbook is docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md).

What it does, in one acknowledged pass on the named account:
  1. refuses unless the account holds a platform role and has MFA enabled;
  2. clears the second factor (secret, pending secret, recovery-code hashes,
     remembered devices) so the next sign-in is password-only;
  3. ends every session: refresh tokens revoked, session_version bumped (every
     access token refused on its next request), privileged sessions revoked;
  4. writes one audit row (action="auth.mfa.reset_by_operator") naming the
     operator, the reason and the ticket, with before/after facts and no secret;
  5. prints the BEFORE / AFTER facts (never a secret, hash or code).

After it, the account signs in with its password, is refused by every
privileged gate with "MFA enrolment required", enrols from the admin shell
(new secret, new recovery codes to store in the vault), signs in again with
the new factor, and only then holds a privileged session.

Usage (dry run first; --apply performs the write):
    cd /app/backend
    python -m scripts.reset_platform_mfa --email founder@example.com \\
        --operator "<name>" --reason "lost authenticator, no recovery codes" \\
        --ticket SUP-123 [--apply]

A production run is a customer-data write under SR-04 / SR-05: it needs its
own authorization, the dry run's output kept with the ticket, and the audit
row checked afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

MFA_FIELDS = ("mfa_secret", "mfa_pending_secret", "mfa_recovery_hashes", "mfa_trusted_devices")
AUDIT_ACTION = "auth.mfa.reset_by_operator"
PLATFORM_ROLES = {"super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def facts(user: Dict[str, Any]) -> Dict[str, Any]:
    """What is printed and audited: never a secret, hash, code or device."""
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "platform_role": user.get("platform_role"),
        "mfa_enabled": bool(user.get("mfa_enabled")),
        "mfa_enrolled_at": user.get("mfa_enrolled_at"),
        "recovery_codes_left": len(user.get("mfa_recovery_hashes") or []),
        "remembered_devices": len(user.get("mfa_trusted_devices") or []),
        "session_version": int(user.get("session_version") or 0),
    }


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--email", required=True)
    ap.add_argument("--operator", required=True, help="who runs this (name or login)")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--ticket", required=True, help="the support ticket or decision reference")
    ap.add_argument("--apply", action="store_true", help="perform the reset (default: dry run)")
    return ap.parse_args(argv)


async def run(db, args, *, out=print) -> int:
    email = args.email.strip().lower()
    user = await db.users.find_one({"email": email}, {"_id": 0})
    if not user:
        out(f"REFUSED: no account for {email}")
        return 2
    before = facts(user)
    out("BEFORE: " + repr(before))
    if (user.get("platform_role") or "").strip().lower() not in PLATFORM_ROLES:
        out("REFUSED: not a platform-role account (a customer turns the factor off from Settings with a code)")
        return 3
    if not user.get("mfa_enabled"):
        out("REFUSED: the second factor is not on; nothing to reset (enrol from the admin shell)")
        return 4
    if not args.apply:
        out("DRY RUN: no change made. Re-run with --apply to reset the second factor and end every session.")
        return 0
    stamp = _now_iso()
    res = await db.users.update_one(
        {"id": user["id"], "mfa_enabled": True},
        {"$set": {"mfa_enabled": False, "mfa_reset_by_operator_at": stamp},
         "$unset": {f: "" for f in MFA_FIELDS},
         "$inc": {"session_version": 1}},
    )
    if not getattr(res, "matched_count", 1):
        out("REFUSED: the account changed under us; nothing written")
        return 5
    await db.refresh_tokens.update_many({"user_id": user["id"], "revoked": False}, {"$set": {"revoked": True}})
    await db.privileged_sessions.update_many({"user_id": user["id"], "revoked_at": None},
                                             {"$set": {"revoked_at": stamp, "revoked_reason": "operator_mfa_reset"}})
    after_row = await db.users.find_one({"id": user["id"]}, {"_id": 0}) or {}
    after = facts(after_row)
    await db.audit_log.insert_one({
        "id": f"audit_{stamp}_{user['id'][:8]}",
        "action": AUDIT_ACTION,
        "actor_user_id": None,
        "actor_role": "operator",
        "operator": args.operator,
        "resource_type": "user",
        "resource_id": user["id"],
        "outcome": "success",
        "status_code": 200,
        "timestamp": stamp,
        "metadata": {"reason": args.reason, "ticket": args.ticket, "before": before, "after": after,
                     "sessions_ended": True, "script": "scripts/reset_platform_mfa.py"},
    })
    out("AFTER:  " + repr(after))
    out("DONE: second factor cleared, every session ended, audit row written. The account must sign in and enrol again.")
    return 0


def main(argv=None, *, db=None, out=print) -> int:
    args = parse_args(list(argv) if argv is not None else sys.argv[1:])
    if db is None:
        from dotenv import load_dotenv
        from motor.motor_asyncio import AsyncIOMotorClient
        load_dotenv(ROOT / ".env")
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[os.environ["DB_NAME"]]
    return asyncio.run(run(db, args, out=out))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
