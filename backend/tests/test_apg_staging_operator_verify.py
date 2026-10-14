"""The Gate D staging-operator demotion verifier, tested offline.

backend/scripts/apg_staging_operator_verify.py signs the demoted staging
operator in, checks that the admin portal refuses it, and signs that one
session out. Codex's review of PR #407 (14 Oct 2026) found that the earlier
shell helper could exit successfully despite a failed sign-in, unexpected
portal access or a failed sign-out, and that an interrupt after sign-in could
leave its session active. These tests pin the corrections with fake HTTP and
database objects; nothing touches the network.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import apg_staging_operator_verify as v  # noqa: E402

UID = v.EXPECTED_USER_ID
EMAIL = v.EXPECTED_EMAIL
PASSWORD = "fixture-password-not-real"
URI = "mongodb+srv://u:p@gate-d.example.invalid/?retryWrites=true"


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _Coll:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows

    @staticmethod
    def _match(row, q):
        for k, val in q.items():
            if isinstance(val, dict) and "$ne" in val:
                if row.get(k) == val["$ne"]:
                    return False
            elif row.get(k) != val:
                return False
        return True

    async def find_one(self, q, projection=None):
        for r in self.rows:
            if self._match(r, q):
                return dict(r)
        return None

    async def count_documents(self, q):
        return sum(1 for r in self.rows if self._match(r, q))

    async def update_one(self, q, upd):
        for r in self.rows:
            if self._match(r, q):
                r.update(upd.get("$set", {}))
                return


class FakeDB:
    def __init__(self, platform_role=None, user_id=UID, other_tokens=0):
        self.users = _Coll([{"id": user_id, "email": EMAIL, "platform_role": platform_role}])
        self.refresh_tokens = _Coll([{"token_hash": f"other-{i}", "user_id": UID, "revoked": False}
                                     for i in range(other_tokens)])


class _R:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHTTP:
    """Scripted API. ``login``/``me``/``assist``/``logout`` set each endpoint's behaviour."""

    def __init__(self, db: FakeDB, *, login=None, me=403, assist=403, logout="ok", user=None,
                 on_probe=None, extra_session=False):
        self.db, self.me, self.assist, self.logout, self.on_probe = db, me, assist, logout, on_probe
        self.extra_session = extra_session
        self.calls: List[str] = []
        self.refresh = "refresh-raw-value-xyz"
        self.access = "access-raw-value-abc"
        u = {"id": UID, "email": EMAIL, "platform_role": None} if user is None else user
        self.login = login if login is not None else (200, {"token": self.access, "refresh_token": self.refresh,
                                                            "user": u})

    async def post(self, path, json=None, headers=None):
        self.calls.append(f"POST {path}")
        if path == "/api/auth/login":
            status, body = self.login
            if status == 200 and isinstance(body, dict) and body.get("refresh_token"):
                self.db.refresh_tokens.rows.append({"token_hash": _sha(body["refresh_token"]), "user_id": UID,
                                                    "revoked": False})
                if self.extra_session:
                    self.db.refresh_tokens.rows.append({"token_hash": "elsewhere", "user_id": UID,
                                                        "revoked": False})
            return _R(status, body)
        if path == "/api/auth/logout":
            if self.logout == "raise":
                raise ConnectionError("transport down")
            if self.logout == "ok":
                await self.db.refresh_tokens.update_one({"token_hash": _sha(json["refresh_token"])},
                                                        {"$set": {"revoked": True}})
                return _R(200, {"ok": True})
            return _R(self.logout, {"detail": "error"})
        raise AssertionError(f"unexpected POST {path}")

    async def get(self, path, params=None, headers=None):
        self.calls.append(f"GET {path}")
        if self.on_probe:
            self.on_probe(path)
        if path == "/api/admin/portal/me":
            return _R(self.me, {})
        if path == "/api/admin/portal/assist/search":
            return _R(self.assist, {})
        raise AssertionError(f"unexpected GET {path}")


def _service():
    return {"id": v.SERVICE_ID, "name": "equinesync-api-app-development",
            "serviceDetails": {"url": v.API_ORIGIN}}


def _env(db_name=v.DB_NAME):
    return [{"envVar": {"key": "MONGO_URL", "value": URI}}, {"envVar": {"key": "DB_NAME", "value": db_name}}]


def run(db=None, http=None, *, service=None, env=None, vault=None, render_key="rnd_test_key",
        capsys=None) -> Dict[str, Any]:
    db = db or FakeDB()
    http = http or FakeHTTP(db)
    made: Dict[str, Any] = {"db": 0}
    ignored: List[int] = []

    def make_db(uri, name):
        made["db"] += 1
        assert uri == URI and name == v.DB_NAME
        return None, db

    def install(loop, task):
        v._IGNORE_HOOK[:] = [lambda: ignored.append(1)]

    vault = vault or {"username": EMAIL, "password": PASSWORD}
    code = v.main([], deps={"render_fetch": lambda sid, key: (service or _service(), env or _env()),
                            "make_db": make_db, "make_http": lambda origin: http,
                            "render_key": lambda: render_key, "vault_read": lambda f: vault[f],
                            "install_signals": install})
    out = capsys.readouterr().out if capsys else ""
    return {"code": code, "db": db, "http": http, "made_db": made["db"], "ignored": ignored, "out": out,
            "summary": json.loads(out) if out else {}}


def _check(summary, name):
    return next((c for c in summary["checks"] if c["name"] == name), None)


def _token_row(db, http):
    return next(r for r in db.refresh_tokens.rows if r["token_hash"] == _sha(http.refresh))


# ---------------------------------------------------------------------------
# Pass path
# ---------------------------------------------------------------------------

def test_pass_requires_every_assertion_and_revokes_only_this_session(capsys):
    r = run(capsys=capsys)
    s = r["summary"]
    assert r["code"] == 0 and s["passed"] is True and s["outcome"] == "probed"
    assert all(c["result"] == "PASS" for c in s["checks"])
    assert _token_row(r["db"], r["http"])["revoked"] is True
    assert r["http"].calls == ["POST /api/auth/login", "GET /api/admin/portal/me",
                               "GET /api/admin/portal/assist/search", "POST /api/auth/logout"]
    assert "logout-all" not in " ".join(r["http"].calls)
    assert r["ignored"], "further interrupts are ignored while cleanup runs"


def test_summary_contains_no_secret_values(capsys):
    r = run(capsys=capsys)
    for secret in (PASSWORD, r["http"].refresh, r["http"].access, URI, "rnd_test_key", _sha(r["http"].refresh)):
        assert secret not in r["out"]


def test_other_sessions_of_the_account_are_never_touched(capsys):
    db = FakeDB(other_tokens=1)
    r = run(db, capsys=capsys)
    assert r["code"] == 0
    assert db.refresh_tokens.rows[0] == {"token_hash": "other-0", "user_id": UID, "revoked": False}


# ---------------------------------------------------------------------------
# Failures exit non-zero
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("login", [(401, {"detail": "Invalid credentials"}), (500, None), (429, {})])
def test_failed_sign_in_exits_nonzero(login, capsys):
    db = FakeDB()
    r = run(db, FakeHTTP(db, login=login), capsys=capsys)
    assert r["code"] == 1 and r["summary"]["passed"] is False
    assert r["summary"]["outcome"] == "failed_login"
    assert "GET /api/admin/portal/me" not in r["http"].calls


def test_mfa_challenge_is_a_failure_not_a_prompt(capsys):
    db = FakeDB()
    r = run(db, FakeHTTP(db, login=(200, {"mfa_required": True, "challenge": "c"})), capsys=capsys)
    assert r["code"] == 1 and _check(r["summary"], "login_no_mfa_challenge")["result"] == "FAIL"


def test_missing_refresh_token_fails_and_session_state_is_unknown(capsys):
    db = FakeDB()
    http = FakeHTTP(db, login=(200, {"token": "access-only", "user": {"id": UID, "email": EMAIL}}))
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1
    assert _check(r["summary"], "login_refresh_token_present")["result"] == "FAIL"
    assert _check(r["summary"], "session_revoked")["result"] == "FAIL"


@pytest.mark.parametrize("user", [
    {"id": "someone-else", "email": EMAIL},
    {"id": UID, "email": "other@fixtures.equinesync.invalid"},
    {"id": UID, "email": EMAIL, "platform_role": "support_admin"},
])
def test_wrong_identity_or_platform_role_at_sign_in_fails_and_still_revokes(user, capsys):
    db = FakeDB()
    http = FakeHTTP(db, user=user)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["outcome"] == "failed_login"
    assert _token_row(db, http)["revoked"] is True


@pytest.mark.parametrize("me,assist", [(200, 403), (403, 200), (401, 403), (403, 500), (404, 403)])
def test_any_portal_status_other_than_403_fails_and_still_revokes(me, assist, capsys):
    db = FakeDB()
    http = FakeHTTP(db, me=me, assist=assist)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["passed"] is False
    assert _token_row(db, http)["revoked"] is True
    assert r["summary"].get("unexpected_portal_access", False) is (200 in (me, assist))


@pytest.mark.parametrize("logout", [500, "raise", 401])
def test_failed_sign_out_exits_nonzero_but_this_row_is_revoked_narrowly(logout, capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, logout=logout)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1
    assert _check(r["summary"], "logout_http_200")["result"] == "FAIL"
    assert _check(r["summary"], "session_revoked")["result"] == "PASS"
    assert _token_row(db, http)["revoked"] is True
    assert db.refresh_tokens.rows[0]["revoked"] is False, "fallback revokes only this run's row"


def test_preflight_role_present_stops_before_any_sign_in(capsys):
    db = FakeDB(platform_role="support_admin")
    r = run(db, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["outcome"] == "failed_preflight"
    assert r["http"].calls == []


def test_preflight_wrong_account_id_stops_before_any_sign_in(capsys):
    db = FakeDB(user_id="not-the-operator")
    r = run(db, capsys=capsys)
    assert r["code"] == 1 and r["http"].calls == []


def test_a_new_active_session_left_behind_fails(capsys):
    db = FakeDB()
    r = run(db, FakeHTTP(db, extra_session=True), capsys=capsys)
    assert r["code"] == 1
    assert _check(r["summary"], "after_no_new_active_sessions")["result"] == "FAIL"


# ---------------------------------------------------------------------------
# Interrupts
# ---------------------------------------------------------------------------

def test_interrupt_after_sign_in_still_revokes_and_exits_130(capsys):
    db = FakeDB()

    def cancel(path):
        if path == "/api/admin/portal/assist/search":
            raise asyncio.CancelledError()
    http = FakeHTTP(db, on_probe=cancel)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 130 and r["summary"]["outcome"] == "interrupted" and r["summary"]["passed"] is False
    assert _token_row(db, http)["revoked"] is True
    assert http.calls[-1] == "POST /api/auth/logout"
    assert r["ignored"]


def test_real_task_cancellation_runs_cleanup():
    db = FakeDB()
    started = asyncio.Event()

    class SlowHTTP(FakeHTTP):
        async def get(self, path, params=None, headers=None):
            started.set()
            await asyncio.sleep(10)

    http = SlowHTTP(db)

    async def scenario():
        task = asyncio.create_task(v.verify(db, http, email=EMAIL, password=PASSWORD))
        await started.wait()
        task.cancel()
        return await task

    m = asyncio.run(scenario())
    assert m["outcome"] == "interrupted"
    assert _token_row(db, http)["revoked"] is True


def test_interrupt_before_sign_in_exits_130_without_login(capsys):
    def key():
        raise KeyboardInterrupt()
    db = FakeDB()
    http = FakeHTTP(db)
    code = v.main([], deps={"render_key": key, "make_http": lambda o: http,
                            "render_fetch": lambda *a: pytest.fail("no Render read after interrupt")})
    assert code == 130 and http.calls == []


# ---------------------------------------------------------------------------
# Refusals before any connection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("service,env", [
    ({"id": "x", "serviceDetails": {"url": "https://api.equine-sync.com"}}, None),
    (None, [{"envVar": {"key": "MONGO_URL", "value": URI}}, {"envVar": {"key": "DB_NAME", "value": "customer_data"}}]),
])
def test_destination_mismatch_refuses_before_database_or_sign_in(service, env, capsys):
    r = run(service=service, env=env, capsys=capsys)
    assert r["code"] == 2 and r["made_db"] == 0 and r["http"].calls == []


def test_vault_item_not_the_dedicated_operator_refuses(capsys):
    r = run(vault={"username": "rian@equine-sync.com", "password": "x"}, capsys=capsys)
    assert r["code"] == 2 and r["made_db"] == 0 and r["http"].calls == []


def test_render_key_is_redacted_from_refusal_messages(capsys):
    def fetch(sid, key):
        raise RuntimeError(f"bad key {key}")
    code = v.main([], deps={"render_fetch": fetch, "render_key": lambda: "rnd_secret_123",
                            "make_db": lambda *a: pytest.fail("no db")})
    out = capsys.readouterr().out
    assert code == 2 and "rnd_secret_123" not in out


def test_passed_rejects_a_summary_missing_any_required_check():
    m = {"outcome": "probed", "errors": [], "checks": [{"name": "login_http_200", "result": "PASS"}]}
    assert v.passed(m) is False
