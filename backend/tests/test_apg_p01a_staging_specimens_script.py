"""The P01-A staging specimen script, tested offline through its real orchestration.

backend/scripts/apg_p01a_staging_specimens.py writes synthetic fixtures to
staging. Codex's re-review of cf83743 reproduced five defects (R-D02a..e)
offline. These tests pin the corrections without any network or real
database:

* R-D02a: destination binding against the staging service's Render
  configuration; a mismatched or unknown destination refuses with zero
  inserts and zero deletes (make_db is never called).
* R-D02b: a collision refusal performs zero writes and zero deletes, even
  when the existing row carries the same run markers.
* R-D02c: partial inserts own only what was inserted; a failed login or
  capture still cleans up and writes a manifest; one failed cleanup
  operation does not stop the others; the exit status is non-zero.
* R-D02d: the search envelope ``{decision, items, count, limit}`` is parsed;
  empty, missing and malformed results fail.
* R-D02e: raw responses are evaluated before sanitization; a numeric
  ``session_version``, a nested token, missing support collections, wrong
  identities and unredacted notes all fail.

Positive Assist responses come from the real admin-portal router over a fake
database seeded with the run's fixture rows, so the evaluator is checked
against the actual endpoint shapes.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests", BACKEND / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import apg_p01a_staging_specimens as s  # noqa: E402
from test_owner_sees_everything import _RichDB  # noqa: E402

from core import audit as audit_mod  # noqa: E402
from core import platform_assist  # noqa: E402
from core.helpers import USER_SECRET_FIELDS  # noqa: E402
from routes.admin_portal import build_router  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D)

ORIGIN = "https://equinesync-api-app-development.onrender.com"
STAGING_URI = "mongodb+srv://u:p@staging-cluster.example.invalid/?retryWrites=true"
OPERATOR = {"id": "fx-operator", "email": "operator@fixtures.equinesync.invalid", "role": "horse_owner",
            "platform_role": "support_admin", "barn_id": "fx-hq", "full_name": "Fixture Operator",
            # P01-D (D-03): the fake authentication layer stands in for a sign-in that completed MFA.
            "_privileged_session": proven_verdict()}


def _service(url=ORIGIN):
    return {"id": "srv-test", "name": "gate-d-app-development", "serviceDetails": {"url": url}}


def _env(uri=STAGING_URI, db="staging_db"):
    return [{"envVar": {"key": "MONGO_URL", "value": uri}}, {"envVar": {"key": "DB_NAME", "value": db}}]


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _Res:
    def __init__(self, n):
        self.deleted_count = n


def _match(row, q):
    for k, v in q.items():
        if isinstance(v, dict) and "$in" in v:
            if row.get(k) not in v["$in"]:
                return False
        elif row.get(k) != v:
            return False
    return True


class FakeColl:
    def __init__(self, name, db):
        self.name, self.db, self.rows = name, db, []

    async def count_documents(self, q):
        self.db.calls.append((self.name, "count"))
        if self.db.reconcile_should_fail:
            raise RuntimeError("simulated reconciliation failure")
        return sum(1 for r in self.rows if _match(r, q))

    async def insert_one(self, doc):
        self.db.calls.append((self.name, "insert"))
        self.db.inserts += 1
        if self.db.fail_insert_at is not None and self.db.inserts == self.db.fail_insert_at:
            raise RuntimeError("simulated insert failure")
        self.rows.append(copy.deepcopy(doc))
        if self.db.apply_then_raise_at is not None and self.db.inserts == self.db.apply_then_raise_at:
            self.db.reconcile_should_fail = self.db.fail_reconcile
            raise RuntimeError("simulated lost acknowledgement (write applied)")

    async def find_one(self, q, projection=None):
        self.db.calls.append((self.name, "find_one"))
        for r in self.rows:
            if _match(r, q):
                return copy.deepcopy(r)
        return None

    async def update_one(self, q, update):
        self.db.calls.append((self.name, "update"))
        if self.name in self.db.fail_update:
            return None  # silently ineffective, like a write that never lands
        for r in self.rows:
            if _match(r, q):
                r.update(update.get("$set") or {})
                return

    async def delete_many(self, q):
        self.db.calls.append((self.name, "delete"))
        if self.name in self.db.fail_delete:
            raise RuntimeError(f"simulated delete failure on {self.name}")
        keep = [r for r in self.rows if not _match(r, q)]
        n = len(self.rows) - len(keep)
        self.rows = keep
        return _Res(n)


class FakeDB:
    def __init__(self, fail_insert_at=None, fail_delete=(), apply_then_raise_at=None, fail_reconcile=False,
                 fail_update=()):
        self.colls: Dict[str, FakeColl] = {}
        self.calls: List[Any] = []
        self.inserts = 0
        self.fail_insert_at = fail_insert_at
        self.fail_delete = set(fail_delete)
        self.apply_then_raise_at = apply_then_raise_at
        self.fail_reconcile = fail_reconcile
        self.reconcile_should_fail = False
        self.fail_update = set(fail_update)

    def __getitem__(self, name):
        if name not in self.colls:
            self.colls[name] = FakeColl(name, self)
        return self.colls[name]

    def __getattr__(self, name):
        if name.startswith("_") or name in ("colls", "calls", "inserts", "fail_insert_at", "fail_delete",
                                            "apply_then_raise_at", "fail_reconcile", "reconcile_should_fail",
                                            "fail_update"):
            raise AttributeError(name)
        return self[name]

    def mutations(self):
        return [c for c in self.calls if c[1] in ("insert", "delete", "update")]


class _Resp:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


class FakeHTTP:
    """Sign-in, logout and audit readback are faked; Assist GETs run through the real router."""

    def __init__(self, db: FakeDB, fx, *, login_fail=None, mutate=None, monkeypatch=None, logout_mode="ok"):
        self.db, self.fx, self.login_fail, self.mutate = db, fx, login_fail, mutate or {}
        self.logout_mode = logout_mode
        self.logouts: List[str] = []
        self.issued: Dict[str, str] = {}
        ids = fx["ids"]
        self.users = {"op": OPERATOR,
                      "cust": next(r for r in fx["rows"]["users"] if r["id"] == ids["cust"]),
                      "badmin": next(r for r in fx["rows"]["users"] if r["id"] == ids["badmin"])}
        captured = []

        async def record(**kw):
            captured.append(kw)

        # P01-E (D-08): the Assist customer-data reads use the fail-closed tier;
        # capture it in the same shape so the audit readback sees every read.
        async def record_required(**kw):
            captured.append(kw)
            kw = dict(kw)
            kw.pop("_db", None)
            return audit_mod.build_entry(**kw)

        if monkeypatch is not None:
            from audit_test_support import fake_audit_store
            fake_audit_store(monkeypatch)
            monkeypatch.setattr("core.audit.record", record)
            monkeypatch.setattr("core.audit.record_required", record_required)
        self.captured = captured

    async def post(self, path, json=None, headers=None):
        if path == "/api/auth/login":
            email = json["email"]
            who = {OPERATOR["email"]: "op", self.users["cust"]["email"]: "cust",
                   self.users["badmin"]["email"]: "badmin"}.get(email)
            if who is None or who == self.login_fail:
                return _Resp(401, {"detail": "Invalid credentials"})
            refresh = f"refresh-{who}-{self.fx['run']}"
            self.issued[who] = refresh
            # like auth_security.issue_refresh_token: a stored row keyed by the token's hash
            self.db["refresh_tokens"].rows.append({"id": f"rt-{who}", "user_id": who, "revoked": False,
                                                   "token_hash": s._token_hash(refresh)})
            return _Resp(200, {"token": f"tok-{who}", "refresh_token": refresh, "user": {"id": "x"}})
        if path == "/api/auth/logout":
            self.logouts.append(json["refresh_token"])
            if self.logout_mode == "http500":
                return _Resp(500, {"detail": "error"})
            if self.logout_mode == "ok":
                for r in self.db["refresh_tokens"].rows:
                    if r["token_hash"] == s._token_hash(json["refresh_token"]):
                        r["revoked"] = True
            return _Resp(200, {"ok": True})  # "200_no_revoke": the route swallowed a revocation error
        return _Resp(404, {})

    def _client(self, who):
        rich = _RichDB()
        for name, coll in self.db.colls.items():
            rich[name].rows += copy.deepcopy(coll.rows)
        user = self.users[who]

        async def current():
            return dict(user)

        app = FastAPI()
        app.include_router(build_router(db=rich, get_current_user=current), prefix="/api")
        return TestClient(app)

    async def get(self, path, params=None, headers=None):
        who = (headers or {}).get("Authorization", "").replace("Bearer tok-", "")
        if path == "/api/admin/portal/audit-logs":
            return _Resp(200, {"items": [{"action": c["action"]} for c in self.captured
                                         if str(c.get("action", "")).startswith("admin.assist.read.")]})
        r = self._client(who).get(path, params=params or {})
        body = r.json()
        for key, fn in self.mutate.items():
            if key in path and r.status_code == 200:  # mutate the successful view, not the denial cases
                body = fn(copy.deepcopy(body))
        return _Resp(r.status_code, body)

    async def aclose(self):
        pass


def _fx(run="abcd1234"):
    return s.build_fixtures(run, "2026-10-13T00:00:00+00:00", hasher=lambda pw: "$2b$12$fixturehash" + pw[:4])


def _orchestrate(db, http, fx):
    clock = iter(f"2026-10-13T00:00:{i:02d}+00:00" for i in range(60))
    return asyncio.run(s.orchestrate(db, http, fx, operator_email=OPERATOR["email"], operator_password="pw",
                                     mfa_prompt=lambda: "000000", now=lambda: next(clock)))


def _main(tmp_path, monkeypatch, *, env=None, service=None, local_uri=None, db=None, http_kw=None, extra=()):
    monkeypatch.setenv("RENDER_API_KEY", "rnd_test")
    monkeypatch.setenv("APG_OPERATOR_PASSWORD", "pw")
    if local_uri is None:
        monkeypatch.delenv("MONGO_URL", raising=False)
    else:
        monkeypatch.setenv("MONGO_URL", local_uri)
    made = {"db": 0}
    db = db or FakeDB()
    holder = {}

    def make_db(uri, name):
        made["db"] += 1
        return None, db

    def make_http(origin):
        fx_seen = holder["fx"]
        return FakeHTTP(db, fx_seen, monkeypatch=monkeypatch, **(http_kw or {}))

    real_build = s.build_fixtures

    def build(run, now, hasher=None):
        holder["fx"] = real_build(run, now, hasher=lambda pw: "$2b$12$fixturehash")
        return holder["fx"]

    monkeypatch.setattr(s, "build_fixtures", build)
    out = tmp_path / "evidence.json"
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--render-service-id", "srv-test", "--operator-email", OPERATOR["email"],
                 "--evidence-out", str(out), "--apply", *extra],
                deps={"render_fetch": lambda sid, key: (service if service is not None else _service(),
                                                        env if env is not None else _env()),
                      "make_db": make_db, "make_http": make_http, "mfa_prompt": lambda: "000000"})
    manifest = json.loads(out.read_text()) if out.exists() else None
    return rc, manifest, made, db, out


# ---------------------------------------------------------------------------
# R-D02a: destination binding before any write
# ---------------------------------------------------------------------------

def test_forbidden_response_keys_cover_the_shared_secret_sets():
    assert set(USER_SECRET_FIELDS) <= s.FORBIDDEN_RESPONSE_KEYS
    assert set(platform_assist.SENSITIVE_KEYS) <= s.FORBIDDEN_RESPONSE_KEYS
    assert "session_version" in s.FORBIDDEN_RESPONSE_KEYS


def test_static_checks_refuse_wrong_hosts_unconfirmed_production_names_and_bad_evidence_paths(tmp_path):
    good = tmp_path / "e.json"
    s.validate_static(ORIGIN, "staging_db", "staging_db", good)
    for origin in ("http://equinesync-api-app-development.onrender.com", "https://api.equine-sync.com"):
        with pytest.raises(s.Refused):
            s.validate_static(origin, "staging_db", "staging_db", good)
    with pytest.raises(s.Refused):
        s.validate_static(ORIGIN, "staging_db", "other", good)
    for name in ("equinesync_production", "EquineSync", "a_prod_copy"):
        with pytest.raises(s.Refused):
            s.validate_static(ORIGIN, name, name, good)
    good.write_text("x")
    with pytest.raises(s.Refused):
        s.validate_static(ORIGIN, "staging_db", "staging_db", good)  # existing file
    with pytest.raises(s.Refused):
        s.validate_static(ORIGIN, "staging_db", "staging_db", tmp_path / "missing" / "e.json")


def test_binding_accepts_only_the_staging_services_own_destination():
    uri, rec = s.resolve_binding(ORIGIN, "staging_db", _service(), _env(), None)
    assert uri == STAGING_URI and rec["db_name"] == "staging_db" and "u:p" not in json.dumps(rec)
    uri2, _ = s.resolve_binding(ORIGIN, "staging_db", _service(), _env(),
                                "mongodb+srv://other:creds@staging-cluster.example.invalid/")
    assert uri2.endswith("staging-cluster.example.invalid/")
    cases = [
        dict(service=None, env_vars=_env(), local_uri=None),                                   # identity missing
        dict(service=_service(), env_vars=None, local_uri=None),
        dict(service=_service("https://api.equine-sync.com"), env_vars=_env(), local_uri=None),  # wrong service
        dict(service=_service(), env_vars=[{"envVar": {"key": "DB_NAME", "value": "staging_db"}}], local_uri=None),
        dict(service=_service(), env_vars=_env(db="other_db"), local_uri=None),                 # db mismatch
        dict(service=_service(), env_vars=_env(db="equinesync_production"), local_uri=None),
        # Codex's probe: customer_data on a production-named cluster
        dict(service=_service(), env_vars=_env(), local_uri="mongodb+srv://production-cluster.example.invalid/"),
    ]
    for c in cases:
        with pytest.raises(s.Refused):
            s.resolve_binding(ORIGIN, "staging_db", c["service"], c["env_vars"], c["local_uri"])


def test_mismatched_or_unknown_destination_performs_zero_inserts_and_zero_deletes(tmp_path, monkeypatch):
    # each case in its own directory so evidence paths never collide
    for i, kwargs in enumerate(({"local_uri": "mongodb+srv://production-cluster.example.invalid/"},
                                {"env": []}, {"service": {}}, {"env": _env(db="customer_data")})):
        d = tmp_path / f"case{i}"
        d.mkdir()
        rc, manifest, made, db, _ = _main(d, monkeypatch, **kwargs)
        assert rc == 2 and made["db"] == 0 and db.mutations() == []
        assert manifest["outcome"] == "refused_binding"
        assert "u:p" not in json.dumps(manifest) and "production-cluster" not in json.dumps(manifest)


# ---------------------------------------------------------------------------
# R-D02b: collision refusal writes and deletes nothing
# ---------------------------------------------------------------------------

def test_collision_refusal_performs_zero_writes_and_zero_deletes():
    fx = _fx()
    db = FakeDB()
    existing = dict(fx["rows"]["users"][0])  # same id, same run marker and provenance
    db["users"].rows.append(existing)
    m = _orchestrate(db, FakeHTTP(db, fx), fx)
    assert m["outcome"] == "refused_collision"
    assert db.mutations() == [] and db["users"].rows == [existing]
    assert not s.run_passed(m)


# ---------------------------------------------------------------------------
# R-D02c: partial inserts, failed sign-in, failed cleanup, manifest always written
# ---------------------------------------------------------------------------

def test_partial_insert_owns_and_removes_only_what_was_inserted(monkeypatch):
    fx = _fx()
    db = FakeDB(fail_insert_at=3)
    bystander = {"id": "someone-else", "apg_run_id": fx["run"], "fixture_provenance": "apg_synthetic"}
    db["users"].rows.append(bystander)
    m = _orchestrate(db, FakeHTTP(db, fx, monkeypatch=monkeypatch), fx)
    assert m["outcome"] == "failed" and m["errors"]["primary"]["message"] == "simulated insert failure"
    assert m["owned"]["users"] == [r["id"] for r in fx["rows"]["users"][:2]]
    assert m["cleanup"]["removed"]["users"] == 2 and m["cleanup"]["residual"]["users"] == 0
    assert db["users"].rows == [bystander]
    assert not s.run_passed(m)


def test_failed_sign_in_still_cleans_up_and_preserves_the_primary_error(monkeypatch):
    fx = _fx()
    db = FakeDB()
    http = FakeHTTP(db, fx, login_fail="op", monkeypatch=monkeypatch)
    m = _orchestrate(db, http, fx)
    assert m["outcome"] == "failed" and "sign-in failed" in m["errors"]["primary"]["message"]
    assert all(v == 0 for v in m["cleanup"]["residual"].values())
    assert all(not c.rows for name, c in db.colls.items() if name in s.SEED_ORDER)
    assert http.logouts == [] and not s.run_passed(m)


def test_one_failed_cleanup_does_not_stop_the_others_and_fails_the_run(monkeypatch):
    fx = _fx()
    db = FakeDB(fail_delete=("barns",))
    m = _orchestrate(db, FakeHTTP(db, fx, monkeypatch=monkeypatch), fx)
    assert m["cleanup"]["removed"]["barns"] == "unknown" and m["cleanup"]["residual"]["barns"] == 1
    for coll in ("users", "horses", "support_tickets"):
        assert m["cleanup"]["residual"][coll] == 0, coll
    assert [e["collection"] for e in m["errors"]["cleanup"]] == ["barns"]
    assert m["errors"]["primary"] is None  # cleanup errors are kept apart from the primary outcome
    assert not s.run_passed(m)


def test_failed_capture_through_main_writes_a_manifest_and_exits_non_zero(tmp_path, monkeypatch):
    rc, manifest, made, db, _ = _main(tmp_path, monkeypatch, http_kw={"login_fail": "cust"})
    assert rc == 1 and made["db"] == 1 and manifest["outcome"] == "failed"
    assert all(v == 0 for v in manifest["cleanup"]["residual"].values())


# ---------------------------------------------------------------------------
# Success through the real endpoint shapes, and session/evidence hygiene
# ---------------------------------------------------------------------------

def test_successful_run_passes_every_check_revokes_only_its_sessions_and_stores_clean_evidence(
        tmp_path, monkeypatch):
    rc, manifest, made, db, out = _main(tmp_path, monkeypatch)
    failed = [c for c in manifest["checks"] if c["result"] != "PASS"]
    assert rc == 0 and not failed, failed
    assert [x["state"] for x in manifest["sessions"]] == ["confirmed"] * 3
    assert {x["method"] for x in manifest["sessions"]} == {"logout"}
    text = out.read_text()
    assert s.SENTINEL not in text and "refresh-op-" not in text and "tok-op" not in text
    assert "u:p" not in text and manifest["binding"]["mongo_host_fingerprint"]
    assert all(not c.rows for name, c in db.colls.items() if name in s.SEED_ORDER)
    assert manifest["audit_readback"]["actions"]  # scoped readback recorded


def test_only_this_runs_refresh_tokens_are_logged_out(monkeypatch):
    fx = _fx()
    db = FakeDB()
    http = FakeHTTP(db, fx, monkeypatch=monkeypatch)
    m = _orchestrate(db, http, fx)
    assert s.run_passed(m), [c for c in m["checks"] if c["result"] != "PASS"]
    assert sorted(http.logouts) == sorted(http.issued.values())


# ---------------------------------------------------------------------------
# R-D02d / R-D02e: raw evaluation against real shapes, with mutations
# ---------------------------------------------------------------------------

def _run_with(monkeypatch, path_part, fn):
    fx = _fx()
    db = FakeDB()
    m = _orchestrate(db, FakeHTTP(db, fx, mutate={path_part: fn}, monkeypatch=monkeypatch), fx)
    return {c["check"]: c["result"] for c in m["checks"]}, m


@pytest.mark.parametrize("label,path_part,fn,expect_fail", [
    ("numeric session_version leak", "/accounts/", lambda b: {**b, "user": {**b["user"], "session_version": 0}},
     "account: 200 and no forbidden field"),
    ("zero password-reset marker leak", "/accounts/",
     lambda b: {**b, "user": {**b["user"], "password_reset_session_version": 0}},
     "account: 200 and no forbidden field"),
    ("positive password-reset marker leak", "/accounts/",
     lambda b: {**b, "user": {**b["user"], "password_reset_session_version": 1}},
     "account: 200 and no forbidden field"),
    ("nested numeric password-reset marker leak", "/horses/",
     lambda b: {**b, "trainer": {**b["trainer"], "deep": [{"password_reset_session_version": 1}]}},
     "horse: 200 and no forbidden field"),
    ("nested token leak", "/horses/", lambda b: {**b, "trainer": {**b["trainer"], "deep": [{"token": "real"}]}},
     "horse: 200 and no forbidden field"),
    ("missing memberships", "/accounts/", lambda b: {k: v for k, v in b.items() if k != "memberships"},
     "account: support collections present"),
    ("wrong user identity", "/accounts/", lambda b: {**b, "user": {**b["user"], "id": "someone-else"}},
     "account: the seeded user"),
    ("unredacted profile notes", "/accounts/",
     lambda b: {**b, "user": {**b["user"], "profile": {"notes": "cus_1234567890abcdef"}}},
     "account: profile.notes present"),
    ("empty horse body", "/horses/", lambda b: {}, "horse: the seeded horse"),
    ("facility missing a member", "/facilities/", lambda b: {**b, "members": b["members"][:1]},
     "facility: the seeded barn"),
    ("search empty items", "/search", lambda b: {**b, "items": []}, "search envelope"),
    ("search missing items", "/search", lambda b: {k: v for k, v in b.items() if k != "items"}, "search envelope"),
    ("search as a bare list (old invented shape)", "/search", lambda b: b["items"], "search envelope"),
])
def test_raw_evaluation_rejects_leaks_and_incomplete_or_wrong_content(monkeypatch, label, path_part, fn,
                                                                      expect_fail):
    results, m = _run_with(monkeypatch, path_part, fn)
    failed = [k for k, v in results.items() if v == "FAIL"]
    assert any(k.startswith(expect_fail) for k in failed), (label, failed)
    assert not s.run_passed(m)


def test_a_leaked_token_cannot_pass_through_redaction(monkeypatch):
    results, m = _run_with(monkeypatch, "/accounts/", lambda b: {**b, "token": "SENTINEL-raw-token"})
    assert results["account: 200 and no forbidden field or sentinel (raw response)"] == "FAIL"
    assert "SENTINEL-raw-token" not in json.dumps(m["responses"])  # evidence is sanitized after evaluation


def test_legal_agreement_data_is_flagged_and_its_values_are_removed_from_capture(monkeypatch):
    fixture = {"accepted_by_user_id": "synthetic-guardian", "ip": "192.0.2.17", "terms_version": "fixture-edition"}
    private = {"signup_consent": fixture, "signup_consent_pending": True,
               "guardian_legal_request": {"user_id": "synthetic-rider", "receipt": fixture}}
    results, manifest = _run_with(monkeypatch, "/accounts/", lambda account: {**account, "fixture": [private]})
    assert results["account: 200 and no forbidden field or sentinel (raw response)"] == "FAIL"
    assert set(s.forbidden_paths(private)) == set(private)
    stored = json.dumps(manifest["responses"])
    for value in ("synthetic-guardian", "synthetic-rider", "192.0.2.17", "fixture-edition"):
        assert value not in stored
    assert all(value == "[forbidden field present: value removed]" for value in s.sanitize(private).values())


def test_dry_run_connects_to_nothing_and_writes_nothing(capsys, tmp_path, monkeypatch):
    called = []
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--render-service-id", "srv-test", "--operator-email", OPERATOR["email"],
                 "--evidence-out", str(tmp_path / "e.json")],
                deps={"render_fetch": lambda *a: called.append("render"), "make_db": lambda *a: called.append("db"),
                      "make_http": lambda *a: called.append("http")})
    out = capsys.readouterr().out
    assert rc == 0 and called == [] and "dry run: nothing written" in out
    assert s.SENTINEL not in out and not (tmp_path / "e.json").exists()


def test_a_sentinel_value_under_an_innocent_key_is_caught_before_sanitization(monkeypatch):
    # sanitize() would turn this value into "[sentinel value removed]"; only raw evaluation sees it
    results, m = _run_with(monkeypatch, "/facilities/",
                           lambda b: {**b, "facility": {**b["facility"], "notes": "SENTINEL-mfa_secret-copy"}})
    assert results["facility: 200 and no forbidden field or sentinel (raw response)"] == "FAIL"
    assert "SENTINEL-mfa_secret-copy" not in json.dumps(m["responses"])


# ---------------------------------------------------------------------------
# R-D02c (rework 3): uncertain inserts and interruption evidence
# ---------------------------------------------------------------------------

def test_an_applied_insert_whose_acknowledgement_failed_is_reconciled_and_removed(monkeypatch):
    fx = _fx()
    db = FakeDB(apply_then_raise_at=2)
    bystander = {"id": "unrelated", "apg_run_id": "other", "fixture_provenance": "apg_synthetic"}
    db["users"].rows.append(bystander)
    m = _orchestrate(db, FakeHTTP(db, fx, monkeypatch=monkeypatch), fx)
    second = fx["rows"]["users"][1]["id"]
    assert m["outcome"] == "failed" and m["inserts"]["users"]["uncertain"] == [second]
    assert m["insert_reconciliation"]["users"][second] == "present" and second in m["owned"]["users"]
    assert m["cleanup"]["residual"]["users"] == 0 and db["users"].rows == [bystander]
    assert not s.run_passed(m)


def test_failed_reconciliation_reports_unknown_residue_never_zero_and_spares_unrelated_rows(monkeypatch):
    fx = _fx()
    db = FakeDB(apply_then_raise_at=2, fail_reconcile=True)
    bystander = {"id": "unrelated", "apg_run_id": "other", "fixture_provenance": "apg_synthetic"}
    db["users"].rows.append(bystander)
    m = _orchestrate(db, FakeHTTP(db, fx, monkeypatch=monkeypatch), fx)
    second = fx["rows"]["users"][1]["id"]
    assert m["insert_reconciliation"]["users"][second] == "unknown"
    assert m["cleanup"]["residual"]["users"] == "unknown"           # never inferred as 0
    assert bystander in db["users"].rows
    assert m["cleanup"]["recovery_filter"]["collections"]["users"][:2] == [r["id"] for r in fx["rows"]["users"][:2]]
    assert not s.run_passed(m)


def test_operator_cancelling_mfa_saves_an_interrupted_manifest_with_cleanup_and_exits_non_zero(tmp_path,
                                                                                               monkeypatch):
    def cancel():
        raise KeyboardInterrupt

    db = FakeDB()
    holder = {}
    monkeypatch.setenv("RENDER_API_KEY", "rnd_test")
    monkeypatch.setenv("APG_OPERATOR_PASSWORD", "pw")
    monkeypatch.delenv("MONGO_URL", raising=False)
    real_build = s.build_fixtures

    def build(run, now, hasher=None):
        holder["fx"] = real_build(run, now, hasher=lambda pw: "$2b$12$fixturehash")
        return holder["fx"]

    class MfaHTTP(FakeHTTP):
        async def post(self, path, json=None, headers=None):
            if path == "/api/auth/login" and json["email"] == OPERATOR["email"]:
                return _Resp(200, {"mfa_required": True, "challenge": "c"})
            return await super().post(path, json=json, headers=headers)

    monkeypatch.setattr(s, "build_fixtures", build)
    out = tmp_path / "e.json"
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--render-service-id", "srv-test", "--operator-email", OPERATOR["email"],
                 "--evidence-out", str(out), "--apply"],
                deps={"render_fetch": lambda sid, key: (_service(), _env()),
                      "make_db": lambda uri, name: (None, db),
                      "make_http": lambda origin: MfaHTTP(db, holder["fx"], monkeypatch=monkeypatch),
                      "mfa_prompt": cancel})
    manifest = json.loads(out.read_text())
    assert rc == 1 and manifest["outcome"] == "interrupted"
    assert manifest["errors"]["primary"]["type"] == "KeyboardInterrupt"
    assert all(v == 0 for v in manifest["cleanup"]["residual"].values())
    assert all(not c.rows for name, c in db.colls.items() if name in s.SEED_ORDER)


# ---------------------------------------------------------------------------
# R-S01: refresh-session cleanup is verified, not assumed
# ---------------------------------------------------------------------------

def _sessions_run(monkeypatch, **http_kw):
    fx = _fx()
    db = FakeDB(fail_update=http_kw.pop("fail_update", ()))
    unrelated = {"id": "rt-other", "user_id": "op", "revoked": False, "token_hash": s._token_hash("someone-else")}
    db["refresh_tokens"].rows.append(unrelated)
    http = FakeHTTP(db, fx, monkeypatch=monkeypatch, **http_kw)
    m = _orchestrate(db, http, fx)
    return m, db, http, unrelated


def test_successful_logout_is_confirmed_by_readback_and_an_unrelated_session_is_untouched(monkeypatch):
    m, db, http, unrelated = _sessions_run(monkeypatch)
    assert [x["state"] for x in m["sessions"]] == ["confirmed"] * 3 and s.run_passed(m)
    assert unrelated in db["refresh_tokens"].rows and unrelated["revoked"] is False
    assert "/api/auth/logout-all" not in json.dumps(m)


@pytest.mark.parametrize("mode", ["http500", "200_no_revoke"])
def test_logout_that_did_not_revoke_is_caught_and_this_runs_row_is_revoked_directly(monkeypatch, mode):
    m, db, http, unrelated = _sessions_run(monkeypatch, logout_mode=mode)
    op = [x for x in m["sessions"] if x["actor"] == "operator"][0]
    assert op["state"] == "confirmed" and op["method"].startswith("direct revocation")
    assert op["logout_http"] == (500 if mode == "http500" else 200)
    run_rows = [r for r in db["refresh_tokens"].rows if r["id"] == "rt-op"]
    assert run_rows and run_rows[0]["revoked"] is True
    assert unrelated["revoked"] is False                        # the operator's other session is preserved


def test_unconfirmable_revocation_fails_the_run(monkeypatch):
    m, db, http, unrelated = _sessions_run(monkeypatch, logout_mode="200_no_revoke", fail_update=("refresh_tokens",))
    assert any(x["state"] == "failed" for x in m["sessions"]) and not s.run_passed(m)
    assert unrelated["revoked"] is False
    text = json.dumps(s.sanitize(m))
    assert "refresh-op-" not in text and s._token_hash("refresh-op-abcd1234") not in text


# ---------------------------------------------------------------------------
# Lifecycle: Render transport failure and resource construction
# ---------------------------------------------------------------------------

def test_render_transport_failure_writes_a_sanitized_pre_mutation_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER_API_KEY", "rnd_secret_value")
    made = []

    def boom(sid, key):
        raise TimeoutError(f"timed out calling render with {key}")

    out = tmp_path / "e.json"
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--render-service-id", "srv-test", "--operator-email", OPERATOR["email"],
                 "--evidence-out", str(out), "--apply"],
                deps={"render_fetch": boom, "make_db": lambda *a: made.append("db"),
                      "make_http": lambda *a: made.append("http")})
    text = out.read_text()
    assert rc == 2 and made == [] and json.loads(text)["outcome"] == "refused_binding"
    assert "rnd_secret_value" not in text


def test_http_client_construction_failure_closes_the_database_client_and_writes_a_manifest(tmp_path,
                                                                                           monkeypatch):
    closed = []

    class Client:
        def close(self):
            closed.append(True)

    monkeypatch.setenv("RENDER_API_KEY", "rnd_test")
    monkeypatch.setenv("APG_OPERATOR_PASSWORD", "pw")
    monkeypatch.delenv("MONGO_URL", raising=False)

    def bad_http(origin):
        raise RuntimeError("cannot construct http client")

    out = tmp_path / "e.json"
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--render-service-id", "srv-test", "--operator-email", OPERATOR["email"],
                 "--evidence-out", str(out), "--apply"],
                deps={"render_fetch": lambda sid, key: (_service(), _env()),
                      "make_db": lambda uri, name: (Client(), FakeDB()), "make_http": bad_http})
    assert rc == 1 and closed == [True] and json.loads(out.read_text())["outcome"] == "failed"
