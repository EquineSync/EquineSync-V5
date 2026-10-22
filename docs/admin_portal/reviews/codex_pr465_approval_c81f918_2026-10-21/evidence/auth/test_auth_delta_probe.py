"""Exact-head PR465 c81f918 fault-model probes; no network or real database.

Executes the actual /auth/mfa/step-up endpoint body and core helpers. The
controlled store supports acknowledged writes, lost acknowledgements, a
pending write that completes after reconciliation, and a superseding stamp.
This is not a real-Mongo wire-timing test or an HTTP dependency-chain test.
"""
import asyncio
import copy
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException, Request
from pymongo.errors import AutoReconnect
from core import mfa, privileged_session as ps
import routes.auth as auth
from test_password_reset_sessions import DB, Collection, matches

CODE = "synthetic-recovery-code"
NEXT_CODE = "synthetic-next-recovery-code"
SECRET = "JBSWY3DPEHPK3PXP"
RESULTS = []


class Coll(Collection):
    mode = None
    pending = None
    fail_read = False
    step_attempts = 0

    async def find_one(self, *args, **kwargs):
        if self.fail_read:
            raise RuntimeError("synthetic read-back unavailable")
        return await super().find_one(*args, **kwargs)

    async def update_one(self, query, update, **kwargs):
        is_step = "step_up_at" in update.get("$set", {})
        mode = self.mode if is_step else None
        if is_step:
            self.mode = None
            self.step_attempts += 1
        if mode in {"zero_match", "factor_replaced"}:
            for row in self.rows:
                if matches(row, query):
                    row["revoked_at"] = datetime.now(timezone.utc).isoformat()
            if mode == "factor_replaced":
                self.db.users.rows[0]["mfa_secret"] = "KRSXG5DSNFXGOIDB"
                self.db.users.rows[0]["mfa_enrolled_at"] = datetime.now(timezone.utc).isoformat()
        if mode == "row_missing":
            self.rows[:] = [row for row in self.rows if not matches(row, query)]
            raise AutoReconnect("synthetic transport failure; row absent on read-back")
        if mode in {"late", "before", "read_failed"}:
            if mode == "late":
                self.pending = (copy.deepcopy(query), copy.deepcopy(update))
            if mode == "read_failed":
                self.fail_read = True
            raise AutoReconnect("synthetic transport outcome unavailable")
        result = await super().update_one(query, update, **kwargs)
        if "$addToSet" in update:
            for row in self.rows:
                if matches(row, query):
                    for key, value in update["$addToSet"].items():
                        if value not in row.setdefault(key, []):
                            row[key].append(value)
        if mode == "superseded":
            # A second, independently authorized step-up replaces the first
            # timestamp before its lost-ack read-back. No operation identity
            # remains to show that the first grant was applied.
            newer = datetime.fromisoformat(update["$set"]["step_up_at"]) + timedelta(microseconds=1)
            await super().update_one(query, {"$set": {"step_up_at": newer.isoformat()}})
        if mode in {"landed", "superseded"}:
            raise AutoReconnect("synthetic acknowledgement lost after persistence")
        return result

    async def flush_pending(self):
        query, update = self.pending
        self.pending = None
        return await super().update_one(query, update)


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
            "mfa_recovery_hashes": [mfa.hash_recovery(CODE), mfa.hash_recovery(NEXT_CODE)]}


async def actor_for(db, claims, path="/api/auth/mfa/step-up"):
    actor = copy.deepcopy(db.users.rows[0])
    actor[ps.VERDICT_KEY] = await ps.evaluate(db, actor, claims, path, method="POST")
    return actor


async def run_case(mode):
    db = Model()
    db.users.rows = [user_row()]
    audits = []
    async def audit_record(**kwargs):
        audits.append(copy.deepcopy(kwargs))
    auth.audit.record = audit_record
    endpoint = next(r.endpoint for r in auth.build_router(db).routes if r.path == "/auth/mfa/step-up")
    request = Request({"type": "http", "method": "POST", "path": "/api/auth/mfa/step-up", "headers": []})
    now = datetime.now(timezone.utc)
    claims = [await ps.open_session(db, db.users.rows[0], amr=["pwd", "otp"], now=now-timedelta(minutes=11)) for _ in range(2)]
    actor = await actor_for(db, claims[0])
    assert actor[ps.VERDICT_KEY]["ok"] and not ps.step_up_fresh(actor)
    db.privileged_sessions.mode = mode
    original_claim = mfa.claim_recovery
    if mode == "gate_refused":
        async def claim_then_refuse(*args, **kwargs):
            claimed = await original_claim(*args, **kwargs)
            actor[ps.VERDICT_KEY]["ok"] = False
            actor[ps.VERDICT_KEY]["code"] = "no_session"
            return claimed
        mfa.claim_recovery = claim_then_refuse
    try:
        answer = await endpoint(auth.MfaCodeBody(code=CODE), request, actor)
        first_status, detail = 200, answer
    except HTTPException as exc:
        first_status, detail = exc.status_code, exc.detail
    mfa.claim_recovery = original_claim
    db.privileged_sessions.fail_read = False
    restored = mfa.hash_recovery(CODE) in db.users.rows[0]["mfa_recovery_hashes"]
    first_before_late = await actor_for(db, claims[0], "/api/admin/billing/dunning/tick")
    fresh_before_late = ps.step_up_fresh(first_before_late)
    if mode == "late":
        assert first_status == 503 and not restored and not fresh_before_late
        # Only now does the unacknowledged server write finish. Its unchanged
        # sid/user/revoked_at filter still matches; keeping the code spent is
        # what prevents this grant and a second session using the same code.
        result = await db.privileged_sessions.flush_pending()
        assert result.matched_count == 1
    if mode == "landed":
        assert first_status == 200 and not restored and fresh_before_late
        assert audits[0]["metadata"]["reconciled"] == "read_back"
    elif mode in {"zero_match", "gate_refused"}:
        assert first_status == 403 and restored and not fresh_before_late
        assert audits[0]["metadata"]["reason"] == "step_up_write_refused"
        assert audits[0]["metadata"]["recovery_code_restored"] is True
        if mode == "gate_refused":
            assert db.privileged_sessions.step_attempts == 0
    elif mode == "factor_replaced":
        assert first_status == 403 and not restored and not fresh_before_late
        assert "could not be restored" in detail
        assert audits[0]["metadata"]["recovery_code_restored"] is False
    else:
        assert first_status == 503 and not restored and "may have been consumed" in detail
        assert audits[0]["metadata"]["reason"] == "step_up_outcome_unknown"
        assert audits[0]["metadata"]["recovery_code_restored"] is False
        assert audits[0]["metadata"]["read_back"] == ("failed" if mode == "read_failed" else "stamp_not_seen")
        assert fresh_before_late is (mode == "superseded")
    other = await actor_for(db, claims[1])
    try:
        reused = await endpoint(auth.MfaCodeBody(code=CODE), request, other)
        reuse_status = 200
        assert reused["verified"]
    except HTTPException as exc:
        reuse_status = exc.status_code
    first = await actor_for(db, claims[0], "/api/admin/billing/dunning/tick")
    second = await actor_for(db, claims[1], "/api/admin/billing/dunning/tick")
    first_fresh, second_fresh = ps.step_up_fresh(first), ps.step_up_fresh(second)
    if mode in {"late", "superseded", "landed"}:
        assert reuse_status == 401 and first_fresh and not second_fresh
        assert ps.enforce_step_up(first)["ok"]
    elif mode in {"zero_match", "gate_refused"}:
        assert reuse_status == 200 and not first_fresh and second_fresh
        assert ps.enforce_step_up(second)["ok"]
    elif mode == "factor_replaced":
        # Changed enrolment invalidates the old second session at its gate.
        assert reuse_status == 403 and not first_fresh and not second_fresh
    else:
        assert reuse_status == 401 and not first_fresh and not second_fresh
        next_result = await endpoint(auth.MfaCodeBody(code=NEXT_CODE), request, other)
        assert next_result["verified"]
    result = {"mode": mode, "first_http_status_equivalent": first_status,
              "recovery_code_restored": restored, "fresh_before_delayed_commit": fresh_before_late,
              "same_code_second_session_status": reuse_status,
              "first_session_passes_sensitive_gate": first_fresh,
              "second_session_passes_sensitive_gate": second_fresh,
              "audit_metadata": [a.get("metadata") for a in audits]}
    RESULTS.append(result)
    Path(os.environ.get("PROBE_RESULT_PATH", str(Path(__file__).with_name("auth_fault_results.json")))).write_text(json.dumps(RESULTS, indent=2)+"\n")
    print(json.dumps(result, sort_keys=True))


@pytest.mark.parametrize("mode", ["landed", "before", "read_failed", "late", "superseded", "row_missing", "zero_match", "gate_refused", "factor_replaced"])
def test_step_up_reconciliation_fault_model(mode):
    asyncio.run(run_case(mode))
