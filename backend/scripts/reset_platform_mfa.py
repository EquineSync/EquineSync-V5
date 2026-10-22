"""backend/scripts/reset_platform_mfa.py — operator recovery for a platform-role
account whose authenticator and every vault-held recovery code are gone
(P01-D, Founder decision D-03 (5); runbook
docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md, path B).

What an --apply run does, as one durable operation on the named account:
  0. records the operation first (collection ``platform_mfa_resets``: a stable
     id, the operator, reason, ticket and the BEFORE facts; never a secret);
  1. clears the second factor (secret, pending secret, recovery-code hashes,
     remembered devices) and, in the same acknowledged write, bumps the
     account's session_version. Every session row and every refresh token
     records the session_version it was issued under, so from this write on
     the privileged-session verdict refuses every older session and
     /auth/refresh refuses every older refresh token, without comparing any
     clock, whether or not the per-row revocations below ever land. The same
     write stamps ``session_barrier_at`` from the database server's clock as
     a second, time-based guard (the API host stamps the rows; a residual
     skew between the two hosts only affects this second guard, never the
     version guard);
  2. revokes every refresh token and every privileged session issued under
     the old session_version (a sign-in made after the reset carries the new
     version and is left alone, so a re-run days later does not end it);
  3. writes one audit row (action="auth.mfa.reset_by_operator", id derived
     from the operation id, so a re-run cannot duplicate it);
  4. reads every outcome back and reports DONE only when all of them hold.

Any step that fails, or whose acknowledgement is lost, leaves the operation
recorded as incomplete and exits 6 with INCOMPLETE (an unexpected error is
caught the same way: the op row records it and the script never dies with a
bare traceback after the factor write). Re-running the same command, with
the SAME --operator and --ticket, resumes it: a write that landed without
its acknowledgement is recognised by the operation id it carries, not
repeated, and nothing is treated as "not written" on the strength of one
failed call. A different operator or ticket is refused (exit 7) so a new
loss is never silently folded into an old operation's audit row. Exit codes:
0 done or dry run; 2 unknown email; 3 not a platform-role account; 4 the
factor is not on and no incomplete operation exists; 5 the account changed
under the write (nothing written); 6 incomplete, re-run to finish; 7 an
incomplete operation exists under another operator or ticket.

After it, the account signs in with its password, is refused by every
privileged gate with "MFA enrolment required", enrols from the admin shell
(new secret, new recovery codes to store in the vault), signs in again with
the new factor, and only then holds a privileged session.

Usage (from the backend directory; dry run first, --apply performs the write):
    cd backend
    python -m scripts.reset_platform_mfa --email founder@example.com \\
        --operator "<name>" --reason "lost authenticator, no recovery codes" \\
        --ticket SUP-123 [--apply]

The database comes from MONGO_URL / DB_NAME in the environment (or
backend/.env, the same file the API reads); the script never picks one on
its own. A production run is a customer-data write under SR-04 / SR-05: it
needs its own authorization, the dry run's output kept with the ticket, and
the audit row checked afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]  # backend/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MFA_FIELDS = ("mfa_secret", "mfa_pending_secret", "mfa_recovery_hashes", "mfa_trusted_devices")
AUDIT_ACTION = "auth.mfa.reset_by_operator"
OPERATIONS = "platform_mfa_resets"
BARRIER_FIELD = "session_barrier_at"
OPERATION_FIELD = "mfa_reset_operation_id"
PLATFORM_ROLES = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")
STEPS = ("factor_cleared", "refresh_revoked", "sessions_revoked", "audit_written")
EXIT_DONE, EXIT_UNKNOWN, EXIT_NOT_PLATFORM, EXIT_NOT_ENABLED, EXIT_CHANGED, EXIT_INCOMPLETE, EXIT_MISMATCH = 0, 2, 3, 4, 5, 6, 7


class Incomplete(Exception):
    """A required outcome is not confirmed; the operation stays open."""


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
        "session_barrier_at": user.get(BARRIER_FIELD),
    }


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="python -m scripts.reset_platform_mfa",
                                 description=__doc__.split("\n")[0].split(" — ", 1)[-1])
    ap.add_argument("--email", required=True)
    ap.add_argument("--operator", required=True, help="who runs this (name or login)")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--ticket", required=True, help="the support ticket or decision reference")
    ap.add_argument("--apply", action="store_true", help="perform the reset (default: dry run)")
    return ap.parse_args(argv)


def audit_id(operation_id: str) -> str:
    return f"audit_{operation_id}"


async def _pending_operation(db, user_id: str) -> Optional[Dict[str, Any]]:
    """The one operation still to finish. ``completed`` and ``refused`` are
    terminal: a refused run (exit 5) wrote nothing and is never resumed."""
    rows = await db[OPERATIONS].find({"user_id": user_id, "state": {"$nin": ["completed", "refused"]}}, {"_id": 0}) \
        .sort("created_at", -1).to_list(length=1)
    return rows[0] if rows else None


async def _server_now_iso(db, out) -> tuple:
    """The database server's clock for the time barrier. Session and refresh
    rows are stamped by the application host's clock, so the time guard
    stays a cross-clock comparison (a residual limitation, kept out of the
    operator's machine at least); the session_version guard is the
    independent fence that needs no clock. Falls back to the local clock
    only when the server will not say, and says so."""
    try:
        hello = await db.command("hello")
        local = hello.get("localTime")
        if local is not None:
            if local.tzinfo is None:
                local = local.replace(tzinfo=timezone.utc)
            return local.astimezone(timezone.utc).isoformat(), "server"
        out("WARNING: the server answered without a clock; the time-based guard uses the local clock "
            "(the session_version guard does not depend on any clock)")
    except Exception as exc:
        out(f"WARNING: could not read the server clock ({type(exc).__name__}); the time-based guard uses the local clock "
            "(the session_version guard does not depend on any clock)")
    return _now_iso(), "local"


async def run(db, args, *, out=print) -> int:
    email = args.email.strip().lower()
    user = await db.users.find_one({"email": email}, {"_id": 0})
    if not user:
        out(f"REFUSED: no account for {email}")
        return EXIT_UNKNOWN
    before = facts(user)
    out("BEFORE: " + repr(before))
    if (user.get("platform_role") or "").strip().lower() not in PLATFORM_ROLES:
        out("REFUSED: not a platform-role account (a customer turns the factor off from Settings with a code)")
        return EXIT_NOT_PLATFORM
    pending = await _pending_operation(db, user["id"])
    if not user.get("mfa_enabled") and not pending:
        out("REFUSED: the second factor is not on and no incomplete reset exists; nothing to reset (enrol from the admin shell)")
        return EXIT_NOT_ENABLED
    if not args.apply:
        if pending:
            done = [s for s in STEPS if (pending.get("steps") or {}).get(s)]
            out(f"DRY RUN: operation {pending['id']} is incomplete (done: {', '.join(done) or 'none'}). "
                "Re-run with --apply to finish it; nothing already done is repeated.")
        else:
            out("DRY RUN: no change made. Re-run with --apply to reset the second factor and end every session.")
        return EXIT_DONE

    stamp, clock_source = await _server_now_iso(db, out)
    if pending:
        op = pending
        if (op.get("operator"), op.get("ticket")) != (args.operator, args.ticket):
            out(f"REFUSED: operation {op['id']} is incomplete and belongs to operator {op.get('operator')!r} under ticket "
                f"{op.get('ticket')!r} (reason: {op.get('reason')!r}, recorded {op.get('created_at')}). Re-run with that "
                "operator and ticket to finish it; a new loss gets its own operation only once this one is complete.")
            return EXIT_MISMATCH
        out(f"RESUME: operation {op['id']} by {op.get('operator')} under {op.get('ticket')} (reason: {op.get('reason')!r}; "
            f"recorded {op.get('created_at')}, state {op.get('state')})")
    else:
        op = {
            "id": f"mfareset_{uuid.uuid4().hex[:12]}", "user_id": user["id"], "email": email,
            "operator": args.operator, "reason": args.reason, "ticket": args.ticket,
            "created_at": stamp, "updated_at": stamp, "state": "intended", "steps": {},
            "before": before, "after": None, "last_error": None, "script": "backend/scripts/reset_platform_mfa.py",
            "clock_source": clock_source,
        }
        try:
            await db[OPERATIONS].insert_one(dict(op))
        except Exception as exc:
            out(f"REFUSED: could not record the operation ({type(exc).__name__}); nothing changed")
            return EXIT_INCOMPLETE
        out(f"INTENT: operation {op['id']} recorded before any change")
    op_id = op["id"]
    steps = dict(op.get("steps") or {})

    async def mark(step: str) -> None:
        steps[step] = _now_iso()
        try:
            await db[OPERATIONS].update_one({"id": op_id}, {"$set": {f"steps.{step}": steps[step], "state": "applied",
                                                                     "updated_at": steps[step]}})
        except Exception as exc:  # the step itself is confirmed; a re-run re-checks it
            out(f"WARNING: step {step} is confirmed but its marker was not recorded ({type(exc).__name__}); a re-run re-checks it")
        out(f"STEP: {step}")

    async def user_row() -> Dict[str, Any]:
        return await db.users.find_one({"id": user["id"]}, {"_id": 0}) or {}

    try:
        # 1. the factor, the session_version bump and the barrier: one write,
        #    applied once per operation whatever the acknowledgement did.
        if not steps.get("factor_cleared"):
            matched: Optional[int]
            try:
                res = await db.users.update_one(
                    {"id": user["id"], "platform_role": {"$in": list(PLATFORM_ROLES)}, OPERATION_FIELD: {"$ne": op_id}},
                    {"$set": {"mfa_enabled": False, "mfa_reset_by_operator_at": stamp, OPERATION_FIELD: op_id,
                              BARRIER_FIELD: stamp},
                     "$unset": {f: "" for f in MFA_FIELDS},
                     "$inc": {"session_version": 1}},
                )
                matched = int(getattr(res, "matched_count", 0) or 0)
            except Exception as exc:
                out(f"WARNING: the factor write did not acknowledge ({type(exc).__name__}); checking whether it landed")
                matched = None
            row = await user_row()
            if row.get(OPERATION_FIELD) != op_id:
                if matched == 0:
                    try:
                        await db[OPERATIONS].update_one({"id": op_id}, {"$set": {"state": "refused", "updated_at": _now_iso(),
                                                                               "last_error": "account changed under the write"}})
                    except Exception as exc:
                        out(f"WARNING: could not mark operation {op_id} refused ({type(exc).__name__}); the next run would "
                            "resume it. Nothing was written to the account.")
                        return EXIT_INCOMPLETE
                    out("REFUSED: the account changed under us (role or state); nothing written")
                    return EXIT_CHANGED
                raise Incomplete("factor_cleared not confirmed")
            await mark("factor_cleared")
        row = await user_row()
        barrier = row.get(BARRIER_FIELD) or stamp
        version = int(row.get("session_version") or 0)
        # Everything issued under an older session_version (or before the field
        # existed) is this reset's to end; what carries the new version was signed
        # in after the reset and stays. No clock is involved in this scoping.
        older = {"$or": [{"session_version": {"$lt": version}}, {"session_version": {"$exists": False}}, {"session_version": None}]}
        old_refresh = {"user_id": user["id"], "revoked": False, **older}
        old_sessions = {"user_id": user["id"], "revoked_at": None, **older}
        newer = {"session_version": {"$gte": version}}

        # 2. refresh tokens issued at or before the barrier (it already refuses them; this is the cleanup)
        if not steps.get("refresh_revoked"):
            try:
                await db.refresh_tokens.update_many(old_refresh, {"$set": {"revoked": True, "revoked_reason": "operator_mfa_reset"}})
            except Exception as exc:
                raise Incomplete(f"refresh_revoked: {type(exc).__name__}")
            if await db.refresh_tokens.count_documents(old_refresh):
                raise Incomplete("refresh_revoked not confirmed")
            await mark("refresh_revoked")

        # 3. privileged sessions that began at or before the barrier (same)
        if not steps.get("sessions_revoked"):
            try:
                await db.privileged_sessions.update_many(old_sessions, {"$set": {"revoked_at": stamp, "revoked_reason": "operator_mfa_reset"}})
            except Exception as exc:
                raise Incomplete(f"sessions_revoked: {type(exc).__name__}")
            if await db.privileged_sessions.count_documents(old_sessions):
                raise Incomplete("sessions_revoked not confirmed")
            await mark("sessions_revoked")

        # 4. one audit row, keyed by the operation (a re-run replaces, never duplicates)
        after = facts(await user_row())
        if not steps.get("audit_written"):
            written_at = _now_iso()
            row = {
                # The shape core/audit.build_entry writes (the portal viewer projects,
                # filters and sorts on ``ts``), with the operator in place of an actor.
                "id": audit_id(op_id), "ts": written_at, "timestamp": written_at, "action": AUDIT_ACTION,
                "actor_user_id": None, "actor_email": None, "actor_role": "operator", "operator": op["operator"],
                "barn_id": None, "ip": None, "request_id": None,
                "resource_type": "user", "resource_id": user["id"], "outcome": "success", "status_code": 200,
                "metadata": {"reason": op["reason"], "ticket": op["ticket"], "operation_id": op_id,
                             "before": op.get("before") or before, "after": after, "sessions_ended": True,
                             "clock_source": op.get("clock_source", clock_source), "barrier": barrier,
                             "script": "backend/scripts/reset_platform_mfa.py"},
            }
            try:
                await db.audit_log.replace_one({"id": row["id"]}, row, upsert=True)
            except Exception as exc:
                raise Incomplete(f"audit_written: {type(exc).__name__}")
            if not await db.audit_log.find_one({"id": row["id"]}, {"_id": 1}):
                raise Incomplete("audit_written not confirmed")
            await mark("audit_written")

        # 5. every required outcome read back before DONE. The factor outcome
        #    is the operation's own mark on the row plus the barrier: the account
        #    may legitimately have re-enrolled between a failed run and this one.
        row = await user_row()
        problems = []
        if not row.get(BARRIER_FIELD) or row.get(OPERATION_FIELD) != op_id:
            problems.append("factor")
        elif row.get("mfa_enabled") and not (row.get("mfa_enrolled_at") or "") > barrier:
            problems.append("factor")
        if await db.refresh_tokens.count_documents(old_refresh):
            problems.append("refresh_tokens")
        if await db.privileged_sessions.count_documents(old_sessions):
            problems.append("privileged_sessions")
        if not await db.audit_log.find_one({"id": audit_id(op_id), "action": AUDIT_ACTION}, {"_id": 1}):
            problems.append("audit")
        if problems:
            raise Incomplete("verification failed: " + ", ".join(problems))
        # What this reset deliberately left alone: sign-ins made after it. Printed so
        # a survivor is seen, never assumed to be legitimate.
        open_new = await db.privileged_sessions.count_documents({"user_id": user["id"], "revoked_at": None, **newer})
        live_new = await db.refresh_tokens.count_documents({"user_id": user["id"], "revoked": False, **newer})
        done_at = _now_iso()
        await db[OPERATIONS].update_one({"id": op_id}, {"$set": {"state": "completed", "after": after,
                                                                 "completed_at": done_at, "updated_at": done_at}})
        out("AFTER:  " + repr(after))
        resumed = " (resumed)" if pending else ""
        out(f"DONE{resumed}: operation {op_id}; second factor cleared at the reset, every session and refresh token issued under "
            f"session_version < {version} ended (barrier {barrier}, clock {op.get('clock_source', clock_source)}), audit row written "
            f"and verified. Sign-ins made after the reset: {open_new} open session(s), {live_new} live refresh token(s). "
            + ("The account has since enrolled a new factor." if row.get("mfa_enabled") else "The account must sign in and enrol again."))
        return EXIT_DONE
    except Incomplete as exc:
        return await _incomplete(db, op_id, str(exc), out)
    except Exception as exc:  # never a bare traceback after the factor write: record, explain, exit 6
        return await _incomplete(db, op_id, f"{type(exc).__name__}: {exc}", out)


async def _incomplete(db, op_id: str, error: str, out) -> int:
    try:
        await db[OPERATIONS].update_one({"id": op_id}, {"$set": {"state": "incomplete", "last_error": error[:200],
                                                                 "updated_at": _now_iso()}})
    except Exception as exc:
        out(f"WARNING: could not record the error on operation {op_id} ({type(exc).__name__}); the row keeps its last state")
    out(f"INCOMPLETE ({error[:200]}): operation {op_id} is recorded; re-run the same command (same operator and ticket) with "
        "--apply to finish it. Nothing already confirmed is repeated. Older sign-ins are already refused by the "
        "session_version guard once the factor write landed.")
    return EXIT_INCOMPLETE


def main(argv=None, *, db=None, out=print) -> int:
    args = parse_args(list(argv) if argv is not None else sys.argv[1:])
    if db is None:
        from dotenv import load_dotenv
        from motor.motor_asyncio import AsyncIOMotorClient
        load_dotenv(ROOT / ".env")
        missing = [k for k in ("MONGO_URL", "DB_NAME") if not os.environ.get(k)]
        if missing:
            out(f"REFUSED: set {' and '.join(missing)} (environment or backend/.env); the script never picks a database")
            return EXIT_INCOMPLETE
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
        db = client[os.environ["DB_NAME"]]
    return asyncio.run(run(db, args, out=out))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
