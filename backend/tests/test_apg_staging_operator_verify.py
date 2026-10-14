"""The Gate D staging-operator demotion verifier, tested offline.

backend/scripts/apg_staging_operator_verify.py signs the demoted staging
operator in, checks that the admin portal refuses it, and signs that one
session out. These tests pin Codex's findings with fake HTTP and database
objects; nothing touches the network.

* #407 review: no exit 0 after a failed sign-in, unexpected portal access or
  a failed sign-out; an interrupt must not leave the session active.
* R-V01: no portal request after any failed login validation; a returned
  token that is not this run's row (wrong owner, or a session that existed
  before the run) is never used for logout and never revoked.
* R-V02: active sessions are compared by identity against the baseline, so a
  baseline session ending cannot hide a new active row; an absent row proves
  nothing unless this run's row was first observed.
* R-V03: signals during sign-in are deferred and the session is cleaned up;
  a lost login response is reconciled through the run's User-Agent marker;
  --recover-run revokes only a named run's rows.
* R-V04: exception text never reaches the output; synthetic secrets injected
  in every phase (and a real h11 malformed-header error) are absent.
* Delta review of d37759b: session reads are exhausted and refused when they
  would exceed MAX_SESSION_ROWS, never truncated; a lost or abandoned sign-in
  keeps its uncertainty and recovery command even when no row is visible yet.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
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
RENDER_KEY = "rnd_fixture_key_not_real"
URI = "mongodb+srv://fxuser:fxpass@gate-d.example.invalid/?retryWrites=true"
RUN = "0123456789abcdef0123456789abcdef"
MARKER = v.marker_for(RUN)


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _iso(delta_min: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=delta_min)).isoformat()


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

def _match(row, q):
    for k, val in q.items():
        if isinstance(val, dict) and "$ne" in val:
            if row.get(k) == val["$ne"]:
                return False
        elif row.get(k) != val:
            return False
    return True


class _Cursor:
    """Faithful to Motor: to_list honours its length, and async iteration yields every row."""

    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length=None):
        return self.rows if length is None else self.rows[:length]

    def __aiter__(self):
        async def gen():
            for r in self.rows:
                yield r
        return gen()


class _Coll:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows
        self.updates: List[Dict[str, Any]] = []
        self.fail_update: Exception | None = None

    async def find_one(self, q, projection=None):
        return next((dict(r) for r in self.rows if _match(r, q)), None)

    def find(self, q, projection=None):
        return _Cursor([dict(r) for r in self.rows if _match(r, q)])

    async def count_documents(self, q):
        return sum(1 for r in self.rows if _match(r, q))

    async def update_one(self, q, upd):
        if self.fail_update:
            raise self.fail_update
        self.updates.append(q)
        for r in self.rows:
            if _match(r, q):
                r.update(upd.get("$set", {}))
                return


def _row(th, user=UID, ua="", revoked=False, created=None):
    return {"token_hash": th, "user_id": user, "user_agent": ua, "revoked": revoked,
            "created_at": created or _iso(-60)}


class FakeDB:
    def __init__(self, platform_role=None, user_id=UID, other_tokens=0):
        self.users = _Coll([{"id": user_id, "email": EMAIL, "platform_role": platform_role}])
        self.refresh_tokens = _Coll([_row(f"other-{i}", ua="Mozilla/5.0") for i in range(other_tokens)])


class _R:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHTTP:
    """Scripted API that issues sessions the way auth_security.issue_refresh_token does (UA stored on the row)."""

    def __init__(self, db: FakeDB, *, status=200, body=None, user=None, me=403, assist=403, logout="ok",
                 on_probe=None, on_login=None, issue=True, lose_response=False, row_user=UID):
        self.db, self.me, self.assist, self.logout = db, me, assist, logout
        self.on_probe, self.on_login, self.issue, self.lose = on_probe, on_login, issue, lose_response
        self.status, self.body, self.row_user = status, body, row_user
        self.calls: List[str] = []
        self.agents: List[str] = []
        self.refresh = "refresh-raw-value-xyz"
        self.access = "access-raw-value-abc"
        self.user = {"id": UID, "email": EMAIL, "platform_role": None} if user is None else user

    async def post(self, path, json=None, headers=None):
        self.calls.append(f"POST {path}")
        self.agents.append((headers or {}).get("User-Agent", ""))
        if path == "/api/auth/login":
            if self.issue:
                self.db.refresh_tokens.rows.append(_row(_sha(self.refresh), user=self.row_user,
                                                        ua=(headers or {}).get("User-Agent", ""),
                                                        created=_iso()))
            if self.on_login:
                self.on_login()
            if self.lose:
                raise ConnectionError(f"lost response for {json['password']}")
            body = self.body if self.body is not None else {"token": self.access, "refresh_token": self.refresh,
                                                            "user": self.user}
            return _R(self.status, body)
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
        self.agents.append((headers or {}).get("User-Agent", ""))
        if self.on_probe:
            await self.on_probe(path, headers)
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


def run(db=None, http=None, *, argv=None, service=None, env=None, vault=None, make_db=None, capsys=None,
        ctl_hook=None) -> Dict[str, Any]:
    db = db or FakeDB()
    http = http or FakeHTTP(db)
    made = {"db": 0}

    def _make_db(uri, name):
        made["db"] += 1
        assert uri == URI and name == v.DB_NAME
        return None, db

    def install(loop, ctl):
        if ctl_hook:
            ctl_hook(ctl)

    vault = vault or {"username": EMAIL, "password": PASSWORD}
    code = v.main(argv or [], deps={
        "render_fetch": lambda sid, key: (service or _service(), env or _env()),
        "make_db": make_db or _make_db, "make_http": lambda origin: http,
        "render_key": lambda: RENDER_KEY, "vault_read": lambda f: vault[f],
        "install_signals": install, "run_id": lambda: RUN})
    cap = capsys.readouterr() if capsys else None
    out = cap.out if cap else ""
    return {"code": code, "db": db, "http": http, "made_db": made["db"], "out": out,
            "err": cap.err if cap else "", "summary": json.loads(out) if out else {}}


def _check(summary, name):
    return next((c for c in summary["checks"] if c["name"] == name), None)


def _run_row(db, http):
    return next(r for r in db.refresh_tokens.rows if r["token_hash"] == _sha(http.refresh))


def _probes(http):
    return [c for c in http.calls if c.startswith("GET /api/admin/portal")]


# ---------------------------------------------------------------------------
# Pass path
# ---------------------------------------------------------------------------

def test_pass_requires_every_assertion_and_revokes_only_this_session(capsys):
    db = FakeDB(other_tokens=1)
    r = run(db, capsys=capsys)
    s = r["summary"]
    assert r["code"] == 0 and s["passed"] is True and s["outcome"] == "probed"
    assert v.REQUIRED_CHECKS <= {c["name"] for c in s["checks"]}
    assert all(c["result"] == "PASS" for c in s["checks"])
    assert _run_row(db, r["http"])["revoked"] is True
    assert db.refresh_tokens.rows[0]["revoked"] is False, "baseline session untouched"
    assert r["http"].calls == ["POST /api/auth/login", "GET /api/admin/portal/me",
                               "GET /api/admin/portal/assist/search", "POST /api/auth/logout"]
    assert set(r["http"].agents) == {MARKER}, "every request carries this run's marker"
    assert s["run_id"] == RUN and s["session"]["state"] == "confirmed"


def test_direct_updates_are_scoped_to_user_marker_and_hash(capsys):
    db = FakeDB()
    r = run(db, capsys=capsys)
    scoped = [q for q in db.refresh_tokens.updates if "user_agent" in q]
    assert scoped and all(q["user_id"] == UID and q["user_agent"] == MARKER and q["token_hash"] == _sha(r["http"].refresh)
                          for q in scoped)


def test_summary_contains_no_secret_values(capsys):
    r = run(capsys=capsys)
    for secret in (PASSWORD, r["http"].refresh, r["http"].access, URI, "fxpass", RENDER_KEY, _sha(r["http"].refresh)):
        assert secret not in r["out"] and secret not in r["err"]


# ---------------------------------------------------------------------------
# R-V01: login validation gates the probes; never mutate a row this run did not create
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kw", [
    {"status": 401, "body": {"detail": "Invalid credentials"}, "issue": False},
    {"status": 500, "body": None, "issue": False},
    {"status": 429, "body": {}, "issue": False},
    {"body": {"mfa_required": True, "challenge": "c"}, "issue": False},
    {"user": {"id": "someone-else", "email": EMAIL}},
    {"user": {"id": UID, "email": "other@fixtures.equinesync.invalid"}},
    {"user": {"id": UID, "email": EMAIL, "platform_role": "support_admin"}},
])
def test_any_failed_login_validation_sends_no_portal_request(kw, capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, **kw)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["outcome"] == "failed_login"
    assert _probes(http) == []
    assert db.refresh_tokens.rows[0]["revoked"] is False
    if kw.get("issue", True):
        assert _run_row(db, http)["revoked"] is True, "this run's issued session is still cleaned up"


def test_missing_refresh_token_sends_no_probe_and_reconciles_the_issued_row(capsys):
    db = FakeDB()
    http = FakeHTTP(db)
    http.body = {"token": http.access, "user": http.user}
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _probes(http) == []
    assert _run_row(db, http)["revoked"] is True and r["summary"]["session"]["reconciled_rows"] == 1
    assert "POST /api/auth/logout" not in http.calls


def test_returned_token_of_another_user_is_never_used_or_revoked(capsys):
    db = FakeDB()
    http = FakeHTTP(db, issue=False, logout=500)
    db.refresh_tokens.rows.append(_row(_sha(http.refresh), user="offline-unrelated-user", ua=MARKER, created=_iso()))
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _probes(http) == [] and "POST /api/auth/logout" not in http.calls
    assert db.refresh_tokens.rows[0]["revoked"] is False
    assert _check(r["summary"], "login_session_attributed")["result"] == "FAIL"


def test_returned_preexisting_operator_session_is_never_used_or_revoked(capsys):
    db = FakeDB()
    http = FakeHTTP(db, issue=False)
    db.refresh_tokens.rows.append(_row(_sha(http.refresh), ua="Mozilla/5.0"))
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _probes(http) == [] and "POST /api/auth/logout" not in http.calls
    assert db.refresh_tokens.rows[0]["revoked"] is False
    assert r["summary"]["session"]["returned_token"].startswith("not attributable")


def test_marker_row_outside_the_time_bound_is_not_attributed(capsys):
    db = FakeDB()
    http = FakeHTTP(db, issue=False)
    db.refresh_tokens.rows.append(_row(_sha(http.refresh), ua=MARKER, created=_iso(-120)))
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _probes(http) == []
    assert db.refresh_tokens.rows[0]["revoked"] is False


# ---------------------------------------------------------------------------
# R-V02: identities, not counts; an absent row proves nothing on its own
# ---------------------------------------------------------------------------

def test_baseline_session_ending_cannot_hide_a_new_active_row(capsys):
    db = FakeDB(other_tokens=1)

    async def concurrent(path, headers):
        if path.endswith("/me"):
            db.refresh_tokens.rows[0]["revoked"] = True                       # an old session ends
            db.refresh_tokens.rows.append(_row("concurrent-new", ua="Mozilla/5.0", created=_iso()))
    http = FakeHTTP(db, on_probe=concurrent)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1
    assert _check(r["summary"], "after_no_new_active_sessions")["result"] == "FAIL"
    assert next(x for x in db.refresh_tokens.rows if x["token_hash"] == "concurrent-new")["revoked"] is False, \
        "a concurrent sign-in is reported, not revoked"
    assert "recovery" in r["summary"]


def test_row_different_from_the_returned_token_is_reconciled_not_trusted(capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, issue=False)

    def create_other():
        db.refresh_tokens.rows.append(_row("unreturned-created", ua=MARKER, created=_iso()))
    http.on_login = create_other
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _probes(http) == []
    assert next(x for x in db.refresh_tokens.rows if x["token_hash"] == "unreturned-created")["revoked"] is True
    assert db.refresh_tokens.rows[0]["revoked"] is False
    assert _check(r["summary"], "session_revoked")["result"] == "FAIL", "returned token never observed"


def test_run_row_deleted_before_cleanup_is_unknown_not_confirmed(capsys):
    db = FakeDB(other_tokens=1)

    async def delete_run_row(path, headers):
        if path.endswith("/search"):
            db.refresh_tokens.rows[:] = [x for x in db.refresh_tokens.rows if x["user_agent"] != MARKER]
    http = FakeHTTP(db, on_probe=delete_run_row)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _check(r["summary"], "session_revoked")["result"] == "FAIL"
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_unknown_after_readback_fails(capsys):
    db = FakeDB()
    http = FakeHTTP(db)
    orig = db.users.find_one
    calls = {"n": 0}

    async def flaky(q, projection=None):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("readback down")
        return await orig(q, projection)
    db.users.find_one = flaky
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _check(r["summary"], "after_state_read")["result"] == "FAIL"


def test_after_identity_and_role_are_rechecked(capsys):
    db = FakeDB()

    async def promote(path, headers):
        if path.endswith("/search"):
            db.users.rows[0]["platform_role"] = "support_admin"
    r = run(db, FakeHTTP(db, on_probe=promote), capsys=capsys)
    assert r["code"] == 1 and _check(r["summary"], "after_no_platform_role")["result"] == "FAIL"


def test_exactly_max_rows_is_a_complete_read_and_passes(capsys):
    db = FakeDB(other_tokens=v.MAX_SESSION_ROWS)
    r = run(db, capsys=capsys)
    assert r["code"] == 0 and r["summary"]["after"]["active_sessions"] == v.MAX_SESSION_ROWS
    assert all(x["revoked"] is False for x in db.refresh_tokens.rows[:v.MAX_SESSION_ROWS])


def test_concurrent_row_beyond_max_rows_is_refused_never_passed(capsys):
    """Codex R-V02 delta: 1,000 baseline sessions plus one new concurrent session must not PASS."""
    db = FakeDB(other_tokens=v.MAX_SESSION_ROWS)

    async def concurrent(path, headers):
        if path.endswith("/me"):
            db.refresh_tokens.rows.append(_row("concurrent-new", ua="Mozilla/5.0", created=_iso()))
    http = FakeHTTP(db, on_probe=concurrent)
    r = run(db, http, capsys=capsys)
    s = r["summary"]
    assert r["code"] == 1 and s["passed"] is False
    assert {"phase": "after", "type": "InventoryOverflow"} in s["diagnostics"]
    assert _check(s, "after_state_read")["result"] == "FAIL"
    assert next(x for x in db.refresh_tokens.rows if x["token_hash"] == "concurrent-new")["revoked"] is False
    assert _run_row(db, http)["revoked"] is True, "the run's own row is still cleaned up"


def test_baseline_beyond_max_rows_is_refused_before_sign_in(capsys):
    db = FakeDB(other_tokens=v.MAX_SESSION_ROWS + 1)
    r = run(db, capsys=capsys)
    assert r["code"] == 1 and r["http"].calls == []
    assert {"phase": "primary", "type": "InventoryOverflow"} in r["summary"]["diagnostics"]


def test_find_all_exhausts_the_cursor_rather_than_a_first_page():
    coll = _Coll([_row(f"h{i}") for i in range(v.MAX_SESSION_ROWS)])
    rows = asyncio.run(v._find_all(coll, {"user_id": UID}, {}))
    assert len(rows) == v.MAX_SESSION_ROWS
    coll.rows.append(_row("one-more"))
    with pytest.raises(v.InventoryOverflow):
        asyncio.run(v._find_all(coll, {"user_id": UID}, {}))


# ---------------------------------------------------------------------------
# Probe and logout failures still clean up narrowly
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("me,assist", [(200, 403), (403, 200), (401, 403), (403, 500), (404, 403)])
def test_any_portal_status_other_than_403_fails_and_still_revokes(me, assist, capsys):
    db = FakeDB()
    http = FakeHTTP(db, me=me, assist=assist)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and _run_row(db, http)["revoked"] is True
    assert r["summary"].get("unexpected_portal_access", False) is (200 in (me, assist))


def test_generic_probe_exception_fails_cleans_up_and_closes(capsys):
    db = FakeDB(other_tokens=1)

    async def boom(path, headers):
        raise OSError("socket reset")
    http = FakeHTTP(db, on_probe=boom)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["diagnostics"] == [{"phase": "primary", "type": "OSError"}]
    assert http.calls[-1] == "POST /api/auth/logout" and _run_row(db, http)["revoked"] is True
    assert db.refresh_tokens.rows[0]["revoked"] is False


@pytest.mark.parametrize("logout", [500, "raise", 401])
def test_failed_sign_out_exits_nonzero_but_this_row_is_revoked_narrowly(logout, capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, logout=logout)
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1
    assert _check(r["summary"], "logout_http_200")["result"] == "FAIL"
    assert _run_row(db, http)["revoked"] is True
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_preflight_role_present_stops_before_any_sign_in(capsys):
    r = run(FakeDB(platform_role="support_admin"), capsys=capsys)
    assert r["code"] == 1 and r["summary"]["outcome"] == "failed_preflight" and r["http"].calls == []


def test_preflight_wrong_account_id_stops_before_any_sign_in(capsys):
    r = run(FakeDB(user_id="not-the-operator"), capsys=capsys)
    assert r["code"] == 1 and r["http"].calls == []


# ---------------------------------------------------------------------------
# R-V03: interrupts and lost responses
# ---------------------------------------------------------------------------

def test_signal_during_sign_in_is_deferred_then_session_cleaned_and_exit_130(capsys):
    db = FakeDB(other_tokens=1)
    holder = {}
    http = FakeHTTP(db)
    http.on_login = lambda: holder["ctl"].signal("SIGINT")      # arrives after the server stored the row
    r = run(db, http, capsys=capsys, ctl_hook=lambda c: holder.setdefault("ctl", c))
    assert r["code"] == 130 and r["summary"]["outcome"] == "interrupted"
    assert _probes(http) == [] and "POST /api/auth/logout" in http.calls
    assert _run_row(db, http)["revoked"] is True and db.refresh_tokens.rows[0]["revoked"] is False


def test_lost_login_response_is_reconciled_by_marker_and_reports_recovery(capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, lose_response=True)
    r = run(db, http, capsys=capsys)
    s = r["summary"]
    assert r["code"] == 1 and _probes(http) == []
    assert _run_row(db, http)["revoked"] is True and s["session"]["reconciled_rows"] == 1
    assert db.refresh_tokens.rows[0]["revoked"] is False
    assert s["diagnostics"] == [{"phase": "login", "type": "ConnectionError"}]
    assert s["login_uncertain"]["reason"] == "transport_error"
    assert f"--recover-run {RUN}" in s["recovery"], "an abandoned response always carries its recovery line"
    assert PASSWORD not in r["out"]


def test_lost_response_with_no_attributable_row_is_unknown_with_recovery(capsys):
    db = FakeDB()

    def stray():
        db.refresh_tokens.rows.append(_row("no-marker-row", ua="", created=_iso()))   # proxy dropped the UA
    http = FakeHTTP(db, lose_response=True, issue=False, on_login=stray)
    r = run(db, http, capsys=capsys)
    s = r["summary"]
    assert r["code"] == 1 and s["session"]["state"].startswith("unknown"), "uncertainty kept, not overwritten"
    assert s["login_uncertain"]["reason"] == "transport_error"
    assert db.refresh_tokens.rows[0]["revoked"] is False, "never guess which session is ours"
    assert _check(s, "after_no_new_active_sessions")["result"] == "FAIL" and "recovery" in s


def test_lost_response_with_zero_rows_visible_keeps_uncertainty_and_recovery(capsys):
    """Codex R-V03 delta: a zero-row snapshot does not settle an uncertain sign-in."""
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, lose_response=True, issue=False)
    r = run(db, http, capsys=capsys)
    s = r["summary"]
    assert r["code"] == 1 and _probes(http) == []
    assert s["login_uncertain"]["reason"] == "transport_error"
    assert s["session"]["state"].startswith("unknown")
    assert f"--recover-run {RUN}" in s["recovery"]
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_deferral_expiry_with_zero_rows_visible_keeps_uncertainty_and_recovery():
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db)
    orig = http.post

    async def hung_without_insert(path, json=None, headers=None):
        if path == "/api/auth/login":
            await asyncio.sleep(30)                 # the server has not inserted anything yet
        return await orig(path, json=json, headers=headers)
    http.post = hung_without_insert
    ctl = v.Interrupts(defer_seconds=0.05)

    async def scenario():
        task = asyncio.create_task(v.verify(db, http, email=EMAIL, password=PASSWORD, run_id=RUN, ctl=ctl))
        ctl.task = task
        await asyncio.sleep(0.01)
        ctl.signal("SIGINT")
        return await asyncio.wait_for(task, 5)

    m = asyncio.run(scenario())
    assert m["outcome"] == "interrupted" and m["login_uncertain"]["reason"] == "deferral_expired"
    assert m["session"]["state"].startswith("unknown") and f"--recover-run {RUN}" in m["recovery"]
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_delayed_server_insert_is_revoked_by_named_run_recovery(capsys):
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db, lose_response=True, issue=False)
    first = run(db, http, capsys=capsys)
    assert first["code"] == 1 and f"--recover-run {RUN}" in first["summary"]["recovery"]
    # The server finishes its insert after the client's cleanup snapshot.
    db.refresh_tokens.rows.append(_row("late-insert", ua=MARKER, created=_iso()))
    db.refresh_tokens.rows.append(_row("someone-elses", ua="Mozilla/5.0", created=_iso()))
    second = run(db, FakeHTTP(db), argv=["--recover-run", RUN], capsys=capsys)
    rows = {x["token_hash"]: x["revoked"] for x in db.refresh_tokens.rows}
    assert second["code"] == 0 and second["summary"]["revoked_confirmed"] == 1
    assert rows == {"other-0": False, "late-insert": True, "someone-elses": False}


def test_signal_during_recovery_is_noted_and_exit_reflects_the_result(capsys):
    db = FakeDB(other_tokens=1)
    db.refresh_tokens.rows.append(_row("run-a", ua=MARKER))
    holder = {}
    orig = db.refresh_tokens.update_one

    async def signal_then_update(q, upd):
        if "ctl" in holder and not holder["ctl"].received:
            holder["ctl"].signal("SIGINT")
        return await orig(q, upd)
    db.refresh_tokens.update_one = signal_then_update
    r = run(db, FakeHTTP(db), argv=["--recover-run", RUN], capsys=capsys,
            ctl_hook=lambda c: holder.setdefault("ctl", c))
    assert r["code"] == 0 and r["summary"]["outcome"] == "recovered"
    assert r["summary"]["interrupt_noted"] == ["SIGINT"]
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_real_task_cancellation_during_probe_runs_cleanup():
    db = FakeDB()
    started = asyncio.Event()

    async def slow(path, headers):
        started.set()
        await asyncio.sleep(10)
    http = FakeHTTP(db, on_probe=slow)
    ctl = v.Interrupts()

    async def scenario():
        task = asyncio.create_task(v.verify(db, http, email=EMAIL, password=PASSWORD, run_id=RUN, ctl=ctl))
        ctl.task = task
        await asyncio.wait_for(started.wait(), 5)     # bounded: a broken login path must not hang the suite
        ctl.signal("SIGTERM")
        return await task

    m = asyncio.run(scenario())
    assert m["outcome"] == "interrupted" and _run_row(db, http)["revoked"] is True


def test_signal_during_cleanup_is_noted_and_exits_130_not_0(capsys):
    db = FakeDB()
    holder = {}
    http = FakeHTTP(db)
    orig = http.post

    async def post(path, json=None, headers=None):
        if path == "/api/auth/logout":
            holder["ctl"].signal("SIGHUP")
            assert holder["ctl"].mode == "ignore"
        return await orig(path, json=json, headers=headers)
    http.post = post
    r = run(db, http, capsys=capsys, ctl_hook=lambda c: holder.setdefault("ctl", c))
    assert r["code"] == 130 and _run_row(db, http)["revoked"] is True
    assert "cleanup continues" in r["err"]


def test_signal_during_a_hung_sign_in_is_cancelled_after_the_bound_and_reconciled():
    """R-V03: deferral is bounded. The login never returns; the signal cancels it after defer_seconds."""
    db = FakeDB(other_tokens=1)
    http = FakeHTTP(db)
    orig = http.post

    async def hung_login(path, json=None, headers=None):
        if path == "/api/auth/login":
            db.refresh_tokens.rows.append(_row(_sha(http.refresh), ua=headers["User-Agent"], created=_iso()))
            await asyncio.sleep(30)                                 # the response never comes
        return await orig(path, json=json, headers=headers)
    http.post = hung_login
    ctl = v.Interrupts(defer_seconds=0.05)

    async def scenario():
        task = asyncio.create_task(v.verify(db, http, email=EMAIL, password=PASSWORD, run_id=RUN, ctl=ctl))
        ctl.task = task
        await asyncio.sleep(0.01)
        ctl.signal("SIGINT")
        assert ctl.mode == "defer" and not task.done(), "not cancelled at once while sign-in is in flight"
        return await asyncio.wait_for(task, 5)

    m = asyncio.run(scenario())
    assert m["outcome"] == "interrupted" and {"phase": "login", "type": "DeferralExpired"} in m["diagnostics"]
    assert _run_row(db, http)["revoked"] is True and m["session"]["reconciled_rows"] == 1
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_interrupt_during_preflight_does_not_misreport_baseline_sessions(capsys):
    db = FakeDB(other_tokens=1)
    holder = {}
    orig = db.users.find_one

    async def interrupt_then_read(q, projection=None):
        if "ctl" in holder and not holder["ctl"].received:
            # Like a real handler: delivered as a loop callback while the task is suspended on I/O.
            asyncio.get_running_loop().call_soon(holder["ctl"].signal, "SIGINT")
            await asyncio.sleep(0.01)
        return await orig(q, projection)
    db.users.find_one = interrupt_then_read
    http = FakeHTTP(db)
    r = run(db, http, capsys=capsys, ctl_hook=lambda c: holder.setdefault("ctl", c))
    s = r["summary"]
    assert r["code"] == 130 and s["outcome"] == "interrupted" and http.calls == []
    assert _check(s, "after_no_new_active_sessions") is None and "recovery" not in s
    assert s["after"]["new_active_sessions"].startswith("not compared")
    assert db.refresh_tokens.rows[0]["revoked"] is False


def test_cancel_requested_between_awaits_does_not_lose_the_summary(capsys):
    """A cancel request made while the task is not suspended is delivered at its next await. If none
    came, asyncio would mark the task cancelled on return and main() would lose the summary."""
    db = FakeDB()
    holder = {}
    orig = db.users.find_one

    async def sync_signal(q, projection=None):
        if "ctl" in holder and not holder["ctl"].received:
            holder["ctl"].signal("SIGINT")          # synchronous: no suspension follows in the fakes
        return await orig(q, projection)
    db.users.find_one = sync_signal
    http = FakeHTTP(db)
    r = run(db, http, capsys=capsys, ctl_hook=lambda c: holder.setdefault("ctl", c))
    s = r["summary"]
    assert r["code"] == 130 and s["outcome"] == "interrupted" and "checks" in s
    assert s["session"]["state"] == "confirmed" and _run_row(db, http)["revoked"] is True


def test_interrupt_before_sign_in_exits_130_without_login(capsys):
    def key():
        raise KeyboardInterrupt()
    http = FakeHTTP(FakeDB())
    code = v.main([], deps={"render_key": key, "make_http": lambda o: http,
                            "render_fetch": lambda *a: pytest.fail("no Render read after interrupt")})
    assert code == 130 and http.calls == []


def test_recover_run_revokes_only_that_runs_rows_for_the_operator(capsys):
    db = FakeDB(other_tokens=1)
    db.refresh_tokens.rows += [_row("run-a", ua=MARKER), _row("run-b", ua=MARKER),
                               _row("other-user", user="someone", ua=MARKER),
                               _row("other-run", ua=v.marker_for("f" * 32))]
    http = FakeHTTP(db)
    r = run(db, http, argv=["--recover-run", RUN], capsys=capsys)
    rows = {x["token_hash"]: x["revoked"] for x in db.refresh_tokens.rows}
    assert r["code"] == 0 and r["summary"]["outcome"] == "recovered" and r["summary"]["revoked_confirmed"] == 2
    assert rows == {"other-0": False, "run-a": True, "run-b": True, "other-user": False, "other-run": False}
    assert http.calls == [], "recovery never signs in"


@pytest.mark.parametrize("bad", ["", "abc", "../x", "0123456789ABCDEF0123456789ABCDEF"])
def test_recover_run_requires_a_run_id(bad, capsys):
    r = run(argv=["--recover-run", bad], capsys=capsys)
    assert r["code"] == 2 and r["made_db"] == 0


# ---------------------------------------------------------------------------
# R-V04: exception text never reaches the output
# ---------------------------------------------------------------------------

def _assert_clean(r, *extra):
    for secret in (PASSWORD, RENDER_KEY, URI, "fxpass", "refresh-raw-value-xyz", "access-raw-value-abc", *extra):
        assert secret not in r["out"] and secret not in r["err"], secret


def test_setup_exception_carrying_the_uri_is_not_printed(capsys):
    def bad_db(uri, name):
        raise RuntimeError(f"cannot reach {uri}")
    r = run(make_db=bad_db, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["diagnostics"] == [{"phase": "setup", "type": "RuntimeError"}]
    _assert_clean(r)


def test_probe_exception_carrying_the_token_is_not_printed(capsys):
    db = FakeDB()

    async def leak(path, headers):
        raise ValueError(f"bad header {headers['Authorization']} {json.dumps(PASSWORD)}")
    r = run(db, FakeHTTP(db, on_probe=leak), capsys=capsys)
    assert r["code"] == 1
    _assert_clean(r)


def test_revocation_exception_carrying_the_refresh_token_is_not_printed(capsys):
    db = FakeDB()
    http = FakeHTTP(db, logout=500)
    db.refresh_tokens.fail_update = RuntimeError(f"write failed for {http.refresh!r}")
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and {"phase": "revoke", "type": "RuntimeError"} in r["summary"]["diagnostics"]
    _assert_clean(r)


def test_real_h11_malformed_header_error_is_not_printed(capsys):
    h11 = pytest.importorskip("h11")
    db = FakeDB()
    bad = "access-raw-value-abc\nX-Injected: 1"
    http = FakeHTTP(db)
    http.access = bad

    async def h11_validate(path, headers):
        h11.Request(method="GET", target=path, headers=[("Host", "x"), ("Authorization", headers["Authorization"])])
    http.on_probe = h11_validate
    r = run(db, http, capsys=capsys)
    assert r["code"] == 1 and r["summary"]["diagnostics"][0]["type"] == "LocalProtocolError"
    _assert_clean(r, bad, json.dumps(bad)[1:-1])


def test_pre_escaped_secret_inside_a_summary_field_is_scrubbed_before_serialisation(capsys):
    db = FakeDB()
    http = FakeHTTP(db)
    http.user = {"id": UID, "email": EMAIL, "platform_role": None, "note": json.dumps(PASSWORD) + repr(RENDER_KEY)}

    async def leak(path, headers):
        raise ValueError(json.dumps(headers["Authorization"]))
    http.on_probe = leak
    r = run(db, http, capsys=capsys)
    _assert_clean(r)


def test_scrub_removes_raw_and_escaped_forms():
    s = 'a"b\\c\nd'
    text = f"{s} {json.dumps(s)} {s!r}"
    assert v.scrub(text, [s]).count("[redacted]") >= 3 and "a\"b" not in v.scrub(text, [s])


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
    m = {"outcome": "probed", "diagnostics": [], "checks": [{"name": "login_http_200", "result": "PASS"}]}
    assert v.passed(m) is False
