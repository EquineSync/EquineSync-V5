"""Network-fenced, in-memory route/helper probes for exact PR465 50ceec4."""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from fastapi import Request
from core import mfa, privileged_session as ps
import routes.auth as auth
from test_password_reset_sessions import DB, Collection, matches

NOW = datetime.now(timezone.utc)
CODE = "synthetic-recovery-code"
SECRET = "JBSWY3DPEHPK3PXP"

class Coll(Collection):
    lost_step_ack = False
    lost_claim_ack = False
    async def update_one(self, query, update, **kwargs):
        result = await super().update_one(query, update, **kwargs)
        if "$addToSet" in update:
            for row in self.rows:
                if matches(row, query):
                    for key, value in update["$addToSet"].items():
                        if value not in row.setdefault(key, []):
                            row[key].append(value)
        if self.lost_step_ack and "step_up_at" in update.get("$set", {}):
            self.lost_step_ack = False
            raise RuntimeError("synthetic lost acknowledgement after persisted step-up")
        if self.lost_claim_ack and "$pull" in update:
            self.lost_claim_ack = False
            raise RuntimeError("synthetic lost acknowledgement after persisted claim")
        return result

class Model(DB):
    names = ("users", "auth_tokens", "refresh_tokens", "mfa_attempts", "privileged_sessions")
    def __init__(self):
        super().__init__()
        for name in self.names:
            setattr(self, name, Coll(self, name))
    def __getitem__(self, key):
        return getattr(self, key)

def user_row():
    return {"id": "synthetic-admin", "role": "horse_owner", "platform_role": "super_admin",
            "session_version": 4, "password_reset_session_version": 4,
            "mfa_enabled": True, "mfa_secret": SECRET,
            "mfa_enrolled_at": "2026-10-01T00:00:00+00:00",
            "mfa_recovery_hashes": [mfa.hash_recovery(CODE)]}

async def noop(**kwargs):
    pass

async def task():
    db = Model()
    db.users.rows = [user_row()]
    auth.audit.record = noop
    router = auth.build_router(db)
    endpoint = next(route.endpoint for route in router.routes if route.path == "/auth/mfa/step-up")
    request = Request({"type": "http", "method": "POST", "path": "/api/auth/mfa/step-up", "headers": []})
    claims1 = await ps.open_session(db, db.users.rows[0], amr=["pwd", "otp"], now=NOW-timedelta(minutes=11))
    claims2 = await ps.open_session(db, db.users.rows[0], amr=["pwd", "otp"], now=NOW-timedelta(minutes=11))
    actor = copy.deepcopy(db.users.rows[0])
    actor[ps.VERDICT_KEY] = await ps.evaluate(db, actor, claims1, "/api/auth/mfa/step-up", method="POST")
    assert actor[ps.VERDICT_KEY]["ok"] and not ps.step_up_fresh(actor)
    db.privileged_sessions.lost_step_ack = True
    raised = False
    try:
        await endpoint(auth.MfaCodeBody(code=CODE), request, actor)
    except RuntimeError:
        raised = True
    assert raised
    assert mfa.hash_recovery(CODE) in db.users.rows[0]["mfa_recovery_hashes"]
    renewed = copy.deepcopy(db.users.rows[0])
    renewed[ps.VERDICT_KEY] = await ps.evaluate(db, renewed, claims1, "/api/admin/billing/dunning/tick", method="POST")
    assert ps.enforce_step_up(renewed)["ok"]
    other = copy.deepcopy(db.users.rows[0])
    other[ps.VERDICT_KEY] = await ps.evaluate(db, other, claims2, "/api/auth/mfa/step-up", method="POST")
    result = await endpoint(auth.MfaCodeBody(code=CODE), request, other)
    assert result["verified"] and result["recovery_code_used"]
    other[ps.VERDICT_KEY] = await ps.evaluate(db, other, claims2, "/api/admin/billing/dunning/tick", method="POST")
    assert ps.enforce_step_up(other)["ok"]
    print("STEP_UP_LOST_ACK: first route raised, first session fresh, same recovery code accepted for second session; both pass sensitive-action gate")
    # Distinct experiment: uncertain atomic claim consumes the code, never returns a proof.
    db2 = Model()
    db2.users.rows = [user_row()]
    db2.users.lost_claim_ack = True
    unknown = False
    try:
        await mfa.claim_recovery(db2.users, "synthetic-admin", CODE, enrolled_at=db2.users.rows[0]["mfa_enrolled_at"],
                                 secret=SECRET, bind={"session_version": 4, "password_reset_session_version": 4})
    except mfa.RecoveryClaimUnknown:
        unknown = True
    assert unknown and mfa.hash_recovery(CODE) not in db2.users.rows[0]["mfa_recovery_hashes"]
    assert await mfa.claim_recovery(db2.users, "synthetic-admin", CODE, enrolled_at=db2.users.rows[0]["mfa_enrolled_at"],
                                    secret=SECRET, bind={"session_version": 4, "password_reset_session_version": 4}) is False
    print("CLAIM_LOST_ACK: outcome unknown; code already consumed; retry with same code false (runbook still-usable claim disproved)")

def test_auth_fault_probes():
    asyncio.run(task())
