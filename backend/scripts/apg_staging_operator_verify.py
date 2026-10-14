"""Verify the demoted Gate D staging operator is denied the admin portal.

Founder decision, 13 Oct 2026: demote the dedicated staging operator
(``UAT_PLATFORM_LOGIN_GATE_D``) on the Gate D app-development service only,
verify its platform role is removed and portal access is denied, and record
the result. This script performs that verification and nothing broader.

What it writes (bounded authentication writes; it is not read-only):

* one sign-in for the dedicated account, which creates one refresh-token
  row and an ``auth.login.success`` audit row;
* the sign-out of exactly that session (``/auth/logout`` with the refresh
  token this run received), which revokes that row and writes an
  ``auth.logout`` audit row. If that does not revoke the row, or the response
  was lost, the row is revoked directly. Never ``logout-all``, never a
  session that existed before the run, never the role.

Attribution (Codex R-V01..R-V03). Every request carries a per-run
User-Agent, ``apg-operator-verify/<run_id>``, which the existing sign-in path
stores on the refresh-token row (``auth_security.issue_refresh_token``). A row
is attributed to this run only if all of these hold: its ``user_id`` is the
expected operator, its ``user_agent`` is this run's marker, its hash was not
in the in-memory baseline taken before sign-in, and its ``created_at`` falls
in the run's time bound. Logout and direct revocation happen only for
attributed rows, and every direct update filters on the user id, the marker
and the row's hash. A returned token that is not an attributed row is never
used for logout or revoked. The run fails and its state is reported as unknown.

Pass conditions (every one must hold; anything failed or unknown exits 1):

1. the destination binds to the staging service's own Render configuration
   (reused ``resolve_binding``); a mismatch refuses before any connection
   (exit 2);
2. before sign-in, the database row for the vault username has the expected
   user id and no platform role;
3. sign-in returns 200 with both tokens, no MFA challenge, the expected user
   id and email and no platform role, and the returned refresh token is an
   attributed row. If any of this fails, no portal request is sent;
4. ``GET /api/admin/portal/me`` and ``GET /api/admin/portal/assist/search``
   both return exactly 403;
5. logout returns 200, and the attributed row is confirmed revoked;
6. afterwards the account still has the expected id and no platform role,
   and the set of active sessions contains no session that was not in the
   baseline (an identity comparison, not a count).

Interrupts. SIGINT, SIGTERM and SIGHUP:
* during the preflight or the portal requests, cancel the run;
* during sign-in, are deferred until the sign-in response (or its transport
  error) is in hand, for at most ``LOGIN_DEFER_SECONDS``, so a session issued
  by the server is still found and cleaned up; if the bound expires the
  sign-in is abandoned and cleanup reconciles by the run marker;
* during cleanup, are ignored until cleanup finishes.

Any signal received during a verification run makes the exit status 130. In
``--recover-run`` mode a signal is noted in the summary and the exit status
reflects the recovery result. A TERM or HUP before the handlers are installed
ends the process before any sign-in, with no summary.
A hard kill (SIGKILL) or power loss can still skip cleanup. A later run does
**not** detect that: it adopts any leftover as baseline. Use
``--recover-run <run_id>`` to revoke the attributed rows of a named earlier
run. It revokes only rows carrying that run's marker for the expected
operator. A sign-in whose response was lost or abandoned keeps an explicit
``login_uncertain`` record and that recovery instruction even when no row is
visible yet: a zero-row read does not prove the server will not finish later.

Session reads are exhausted, never truncated. If the account has more than
``MAX_SESSION_ROWS`` active or marked rows the read is refused as incomplete
and the run fails rather than compare a partial inventory.

Output. The printed summary holds statuses, counts, the run id and phase/type
diagnostics only, never exception text. As a second barrier, every known
secret value (the Render key, password, connection string and both tokens) is
scrubbed from each string field before serialisation and from the serialised
text, in its raw, JSON-escaped, repr-escaped and unicode-escaped forms. Values
that arrive already escaped more than once are not claimed to be caught by
that barrier; the first barrier is that no exception text is ever stored.

Run from ``backend/``::

    python scripts/apg_staging_operator_verify.py
    python scripts/apg_staging_operator_verify.py --recover-run <run_id>
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import re
import signal
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apg_p01a_staging_specimens import (  # noqa: E402  (reviewed helpers, reused unchanged)
    Refused,
    _make_db,
    _make_http,
    _render_fetch,
    _token_hash,
    resolve_binding,
)

API_ORIGIN = "https://equinesync-api-app-development.onrender.com"
SERVICE_ID = "srv-dac5ttp5efls73flnsgg"
DB_NAME = "equinesync_gate_d_app_development"
EXPECTED_USER_ID = "2fc5f52d-194f-4f20-b6f0-8811d11e799a"
EXPECTED_EMAIL = "apg-staging-operator@fixtures.equinesync.invalid"
VAULT_ITEM = "UAT_PLATFORM_LOGIN_GATE_D"
VAULT = "EquineSync Development"
MARKER_PREFIX = "apg-operator-verify/"
RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
TIME_BOUND = timedelta(minutes=10)
MAX_SESSION_ROWS = 1000      # a read that would exceed this is refused as incomplete, never truncated
LOGIN_DEFER_SECONDS = 20.0   # a signal during sign-in waits at most this long for the response (bounded deferral)
PORTAL_PROBES = (("portal_me", "/api/admin/portal/me", None),
                 ("assist_search", "/api/admin/portal/assist/search", {"q": "x"}))
REQUIRED_CHECKS = frozenset({
    "preflight_account_identity", "preflight_no_platform_role", "login_http_200", "login_no_mfa_challenge",
    "login_access_token_present", "login_refresh_token_present", "login_user_id", "login_user_email",
    "login_no_platform_role", "login_session_attributed", "portal_me_http_403", "assist_search_http_403",
    "logout_http_200", "session_revoked", "after_account_identity", "after_no_platform_role",
    "after_no_new_active_sessions", "no_interrupt",
})

EXIT_PASS, EXIT_FAIL, EXIT_REFUSED, EXIT_INTERRUPTED = 0, 1, 2, 130


def _now() -> datetime:
    return datetime.now(timezone.utc)


def marker_for(run_id: str) -> str:
    return MARKER_PREFIX + run_id


class InventoryOverflow(Exception):
    """A session read matched more rows than MAX_SESSION_ROWS: the inventory is incomplete."""


def _diag(phase: str, exc: BaseException) -> Dict[str, str]:
    """Controlled diagnostic: the phase and the exception type, never its text (R-V04)."""
    return {"phase": phase, "type": type(exc).__name__}


def scrub(text: str, secrets: Iterable[Optional[str]]) -> str:
    """Remove every known secret value, and its JSON-, repr- or unicode-escaped form, from a string."""
    for s in sorted({x for x in secrets if x and len(x) >= 4}, key=len, reverse=True):
        for form in {s, json.dumps(s)[1:-1], repr(s)[1:-1], s.encode("unicode_escape").decode()}:
            if form:
                text = text.replace(form, "[redacted]")
    return text


def scrub_obj(obj: Any, secrets: Iterable[Optional[str]]) -> Any:
    """scrub() applied to every string inside a structure, before it is serialised."""
    if isinstance(obj, str):
        return scrub(obj, secrets)
    if isinstance(obj, dict):
        return {k: scrub_obj(x, secrets) for k, x in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(x, secrets) for x in obj]
    return obj


# ---------------------------------------------------------------------------
# Interrupt control (cancel / defer / ignore)
# ---------------------------------------------------------------------------

class Interrupts:
    """What a signal does depends on the phase: cancel the run, wait for sign-in, or wait for cleanup."""

    def __init__(self, defer_seconds: float = LOGIN_DEFER_SECONDS) -> None:
        self.mode = "cancel"
        self.received: List[str] = []
        self.task: Optional[asyncio.Task] = None
        self.defer_seconds = defer_seconds
        self._timer: Optional[asyncio.TimerHandle] = None

    def _cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def signal(self, name: str) -> None:
        self.received.append(name)
        if self.mode == "cancel":
            self._cancel()
        elif self.mode == "defer":
            # Wait for the sign-in response so an issued session is known, but not for ever.
            if self._timer is None:
                self._timer = asyncio.get_event_loop().call_later(self.defer_seconds, self._deferred_cancel)
            print("sign-in in flight; interrupt deferred until its response or "
                  f"{self.defer_seconds:g}s", file=sys.stderr)
        else:
            print("cleanup in progress; interrupt noted, cleanup continues", file=sys.stderr)

    def _deferred_cancel(self) -> None:
        if self.mode == "defer":
            self._cancel()

    def leave_defer(self, mode: str) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.mode = mode


def _install_signals(loop, ctl: Interrupts) -> None:  # pragma: no cover - exercised by real-signal probes
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, ctl.signal, sig.name)


# ---------------------------------------------------------------------------
# Database reads (identities kept in memory only; never printed)
# ---------------------------------------------------------------------------

async def _account(db, email: str) -> Dict[str, Any]:
    row = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "platform_role": 1})
    if not row:
        return {"found": False}
    return {"found": True, "user_id": row.get("id"), "platform_role": row.get("platform_role") or None}


async def _active_hashes(db) -> Set[str]:
    rows = await _find_all(db.refresh_tokens, {"user_id": EXPECTED_USER_ID, "revoked": {"$ne": True}},
                           {"_id": 0, "token_hash": 1})
    return {r["token_hash"] for r in rows if r.get("token_hash")}


async def _find_all(coll, query, projection) -> List[Dict[str, Any]]:
    """Exhaust the cursor; refuse (InventoryOverflow) rather than return a partial result (R-V02)."""
    out: List[Dict[str, Any]] = []
    async for row in coll.find(query, projection):
        out.append(row)
        if len(out) > MAX_SESSION_ROWS:
            raise InventoryOverflow(f"more than {MAX_SESSION_ROWS} rows")
    return out


def _parse_ts(value: Any) -> Optional[datetime]:
    try:
        ts = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


async def _attributed_rows(db, marker: str, baseline: Set[str], started: datetime) -> Dict[str, Dict[str, Any]]:
    """This run's refresh-token rows: expected user, this run's marker, not baseline, inside the time bound."""
    rows = await _find_all(db.refresh_tokens, {"user_id": EXPECTED_USER_ID, "user_agent": marker},
                           {"_id": 0, "token_hash": 1, "user_id": 1, "user_agent": 1, "created_at": 1,
                            "revoked": 1})
    out = {}
    for r in rows:
        ts = _parse_ts(r.get("created_at"))
        if (r.get("token_hash") and r["token_hash"] not in baseline and r.get("user_id") == EXPECTED_USER_ID
                and r.get("user_agent") == marker and ts is not None
                and started - TIME_BOUND <= ts <= _now() + TIME_BOUND):
            out[r["token_hash"]] = r
    return out


async def _revoke_attributed(db, token_hash: str, marker: str) -> Optional[bool]:
    """Revoke one attributed row (filter: hash + expected user + marker). True revoked/absent, None unknown."""
    q = {"token_hash": token_hash, "user_id": EXPECTED_USER_ID, "user_agent": marker}
    await db.refresh_tokens.update_one({**q, "revoked": {"$ne": True}}, {"$set": {"revoked": True}})
    row = await db.refresh_tokens.find_one(q, {"_id": 0, "revoked": 1})
    return row is None or bool(row.get("revoked"))


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _check(m: Dict[str, Any], name: str, ok: bool, detail: Any = "") -> bool:
    m["checks"].append({"name": name, "result": "PASS" if ok else "FAIL", "detail": detail})
    return bool(ok)


async def verify(db, http, *, email: str, password: str, run_id: str, ctl: Interrupts) -> Dict[str, Any]:
    """Run the verification. Always returns a summary; cleanup runs on every path after sign-in starts."""
    marker = marker_for(run_id)
    headers = {"User-Agent": marker}
    m: Dict[str, Any] = {"run_id": run_id, "started_at": _now().isoformat(timespec="seconds"), "checks": [],
                         "diagnostics": [], "session": {"state": "not_started"}}
    baseline: Optional[Set[str]] = None      # None until taken: nothing to compare against before then
    started = _now()
    login_attempted = False
    token = refresh = ""
    ctl.mode = "cancel"
    try:
        before = await _account(db, email)
        baseline = await _active_hashes(db)
        m["before"] = {"user_id": before.get("user_id"), "platform_role": before.get("platform_role"),
                       "active_sessions": len(baseline)}
        if not (_check(m, "preflight_account_identity",
                       before.get("found") and before.get("user_id") == EXPECTED_USER_ID, before.get("user_id"))
                and _check(m, "preflight_no_platform_role", before.get("found") and
                           before.get("platform_role") is None, before.get("platform_role"))):
            m["outcome"] = "failed_preflight"
            return m

        # Sign-in: signals are deferred so an issued session is always known before cleanup (R-V03).
        ctl.mode = "defer"
        started = _now()
        login_attempted = True
        m["session"] = {"state": "login_sent"}
        r = None
        try:
            r = await http.post("/api/auth/login", json={"email": email, "password": password}, headers=headers)
        except asyncio.CancelledError:          # the bounded deferral expired: treat as a lost response
            m["diagnostics"].append({"phase": "login", "type": "DeferralExpired"})
            m["session"] = {"state": "login_response_lost"}
            m["login_uncertain"] = {"reason": "deferral_expired",
                                    "meaning": "the server may still have issued a session; see recovery"}
        except Exception as exc:  # noqa: BLE001 - lost response: reconciled in cleanup
            m["diagnostics"].append(_diag("login", exc))
            m["session"] = {"state": "login_response_lost"}
            m["login_uncertain"] = {"reason": "transport_error",
                                    "meaning": "the server may still have issued a session; see recovery"}
        ctl.leave_defer("cancel")
        b: Dict[str, Any] = {}
        if r is not None:
            try:
                b = r.json()
            except Exception:  # noqa: BLE001
                b = {}
            b = b if isinstance(b, dict) else {}
            token, refresh = b.get("token") or "", b.get("refresh_token") or ""
            m["session"] = {"state": "login_response"}
        user = b.get("user") if isinstance(b.get("user"), dict) else {}
        attributed = await _attributed_rows(db, marker, baseline, started) if r is not None else {}
        owned = bool(refresh) and _token_hash(refresh) in attributed
        login_ok = all([
            _check(m, "login_http_200", r is not None and r.status_code == 200,
                   r.status_code if r is not None else "no response"),
            _check(m, "login_no_mfa_challenge", r is not None and not b.get("mfa_required")),
            _check(m, "login_access_token_present", bool(token)),
            _check(m, "login_refresh_token_present", bool(refresh)),
            _check(m, "login_user_id", user.get("id") == EXPECTED_USER_ID, user.get("id")),
            _check(m, "login_user_email", (user.get("email") or "").lower() == EXPECTED_EMAIL),
            _check(m, "login_no_platform_role", r is not None and not user.get("platform_role"),
                   user.get("platform_role")),
            _check(m, "login_session_attributed", owned),
        ])
        if ctl.received:
            m["outcome"] = "interrupted"
        elif not login_ok:
            m["outcome"] = "failed_login"      # no portal request on any failed login validation (R-V01)
        else:
            for name, path, params in PORTAL_PROBES:
                pr = await http.get(path, params=params, headers={**headers, "Authorization": f"Bearer {token}"})
                _check(m, f"{name}_http_403", pr.status_code == 403, pr.status_code)
                if 200 <= pr.status_code < 300:
                    m["unexpected_portal_access"] = True
            m["outcome"] = "probed"
    except asyncio.CancelledError:
        m["outcome"] = "interrupted"
    except Exception as exc:  # noqa: BLE001
        m["outcome"] = "failed"
        m["diagnostics"].append(_diag("primary", exc))
    finally:
        ctl.leave_defer("ignore")
        if login_attempted and baseline is not None:
            await _cleanup(db, http, m, baseline=baseline, marker=marker, started=started, token=token,
                           refresh=refresh, headers=headers)
        await _after(db, email, m, baseline)
        _check(m, "no_interrupt", not ctl.received, ctl.received or "")
        if ctl.received and m.get("outcome") != "failed_preflight":
            m["outcome"] = "interrupted"
        await _settle_pending_cancel()
        m["finished_at"] = _now().isoformat(timespec="seconds")
        m["_token"], m["_refresh"] = token, refresh   # popped by main() for the output scrub; never printed
    return m


async def _settle_pending_cancel() -> None:
    """Deliver and absorb a cancel request that was made but never reached an await.

    A cancel requested while the task was not suspended is delivered at its next suspension; if the
    coroutine returned first, asyncio would mark the task cancelled and the summary would be lost.
    Cleanup has finished and the interrupt mode is "ignore", so no new request can arrive here.
    """
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        pass


async def _cleanup(db, http, m, *, baseline, marker, started, token, refresh, headers) -> None:
    s = m["session"]
    try:
        attributed = await _attributed_rows(db, marker, baseline, started)
    except Exception as exc:  # noqa: BLE001
        m["diagnostics"].append(_diag("cleanup_read", exc))
        s.update({"state": "unknown"})
        _check(m, "session_revoked", False, "unknown")
        return
    returned = _token_hash(refresh) if refresh else None
    s["attributed_rows"] = len(attributed)
    if returned and returned not in attributed:
        # Not this run's row: never used for logout, never revoked (R-V01).
        s["returned_token"] = "not attributable to this run; not used"
    results: List[Optional[bool]] = []
    for th in attributed:
        if th == returned and token:
            try:
                lr = await http.post("/api/auth/logout", json={"refresh_token": refresh},
                                     headers={**headers, "Authorization": f"Bearer {token}"})
                s["logout_http"] = lr.status_code
            except Exception as exc:  # noqa: BLE001
                s["logout_http"] = "error"
                m["diagnostics"].append(_diag("logout", exc))
        else:
            s["reconciled_rows"] = s.get("reconciled_rows", 0) + 1
        try:
            results.append(await _revoke_attributed(db, th, marker))
        except Exception as exc:  # noqa: BLE001
            m["diagnostics"].append(_diag("revoke", exc))
            results.append(None)
    if "logout_http" in s:
        _check(m, "logout_http_200", s["logout_http"] == 200, s["logout_http"])
    if not attributed and m.get("login_uncertain"):
        # Uncertainty is kept apart from this observation: zero rows now do not settle it (R-V03).
        s["state"] = "unknown: login outcome uncertain and no attributable row visible yet"
    elif not attributed:
        s["state"] = "no attributable session found"
    elif all(x is True for x in results):
        s["state"] = "confirmed"
    else:
        s["state"] = "unknown"
    # Confirmed only for a row this run is proven to have created (R-V02).
    _check(m, "session_revoked", s["state"] == "confirmed" and returned in attributed, s["state"])


async def _after(db, email: str, m: Dict[str, Any], baseline: Optional[Set[str]]) -> None:
    try:
        after = await _account(db, email)
        active = await _active_hashes(db)
    except Exception as exc:  # noqa: BLE001
        m["diagnostics"].append(_diag("after", exc))
        _check(m, "after_state_read", False, "unknown")
        if m.get("login_uncertain"):
            m["recovery"] = f"python scripts/apg_staging_operator_verify.py --recover-run {m['run_id']}"
        return
    m["after"] = {"user_id": after.get("user_id"), "platform_role": after.get("platform_role"),
                  "active_sessions": len(active)}
    _check(m, "after_account_identity", after.get("found") and after.get("user_id") == EXPECTED_USER_ID,
           after.get("user_id"))
    _check(m, "after_no_platform_role", after.get("found") and after.get("platform_role") is None,
           after.get("platform_role"))
    if baseline is None:
        m["after"]["new_active_sessions"] = "not compared: interrupted before the baseline was taken"
        return
    new_active = active - baseline
    m["after"]["new_active_sessions"] = len(new_active)
    # Identity comparison: any active session not in the baseline fails, whoever created it (R-V02).
    _check(m, "after_no_new_active_sessions", not new_active, len(new_active))
    if new_active or m.get("login_uncertain") or str(m["session"].get("state", "")).startswith("unknown") \
            or m["session"].get("state") == "login_response_lost":
        m["recovery"] = (f"python scripts/apg_staging_operator_verify.py --recover-run {m['run_id']} "
                         "(revokes only this run's attributed rows; a row the marker never reached "
                         "cannot be found this way)")


def passed(m: Dict[str, Any]) -> bool:
    names = {c["name"] for c in m.get("checks", [])}
    return bool(m.get("outcome") == "probed" and REQUIRED_CHECKS <= names and not m.get("diagnostics")
                and all(c["result"] == "PASS" for c in m["checks"]))


async def recover(db, run_id: str) -> Dict[str, Any]:
    """Revoke the attributed rows of a named earlier run: expected user + that run's marker only."""
    marker = marker_for(run_id)
    rows = await _find_all(db.refresh_tokens, {"user_id": EXPECTED_USER_ID, "user_agent": marker,
                                               "revoked": {"$ne": True}}, {"_id": 0, "token_hash": 1})
    results = [await _revoke_attributed(db, r["token_hash"], marker) for r in rows if r.get("token_hash")]
    remaining = await db.refresh_tokens.count_documents({"user_id": EXPECTED_USER_ID, "user_agent": marker,
                                                         "revoked": {"$ne": True}})
    return {"mode": "recover", "run_id": run_id, "active_rows_found": len(rows),
            "revoked_confirmed": sum(1 for x in results if x is True), "remaining_active": remaining,
            "outcome": "recovered" if remaining == 0 and all(results) else "unknown"}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _vault_read(field: str) -> str:  # pragma: no cover - external tool
    args = ["op", "item", "get", VAULT_ITEM, "--vault", VAULT, "--fields", f"label={field}"]
    if field == "password":
        args.append("--reveal")
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return out.rstrip("\n")


def main(argv: Optional[List[str]] = None, deps: Optional[Dict[str, Callable]] = None) -> int:
    deps = {"render_fetch": _render_fetch, "make_db": _make_db, "make_http": _make_http,
            "render_key": lambda: getpass.getpass("Render API key (hidden): "),
            "vault_read": _vault_read, "install_signals": _install_signals,
            "run_id": lambda: uuid.uuid4().hex, **(deps or {})}
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--recover-run", metavar="RUN_ID", help="revoke the attributed rows of a named earlier run")
    args = p.parse_args(argv)
    summary: Dict[str, Any] = {"service_id": SERVICE_ID, "db_name": DB_NAME, "api_origin": API_ORIGIN}
    secrets: List[Optional[str]] = []

    def emit(code: int) -> int:
        summary["passed"] = code == EXIT_PASS
        print(scrub(json.dumps(scrub_obj(summary, secrets), indent=1, default=str), secrets))
        return code

    if args.recover_run is not None and not RUN_ID_RE.match(args.recover_run):
        summary.update({"outcome": "refused", "reason": "--recover-run needs a 32-hex run id"})
        return emit(EXIT_REFUSED)

    uri = email = password = ""
    try:
        api_key = deps["render_key"]().strip()
        secrets.append(api_key)
        if not api_key:
            raise Refused("no Render API key given")
        service, env_vars = deps["render_fetch"](SERVICE_ID, api_key)
        uri, binding = resolve_binding(API_ORIGIN, DB_NAME, service, env_vars, None)
        secrets.append(uri)
        summary["binding"] = binding
        if args.recover_run is None:
            email = deps["vault_read"]("username").strip().lower()
            password = deps["vault_read"]("password")
            secrets.append(password)
            if email != EXPECTED_EMAIL or not password:
                raise Refused(f"vault item {VAULT_ITEM} does not hold the dedicated operator login")
    except KeyboardInterrupt:
        summary.update({"outcome": "interrupted before sign-in"})
        return emit(EXIT_INTERRUPTED)
    except BaseException as exc:  # noqa: BLE001 - refusal or transport failure before any sign-in
        summary.update({"outcome": "refused",
                        "reason": str(exc) if isinstance(exc, Refused) else f"{type(exc).__name__} before sign-in"})
        return emit(EXIT_REFUSED)

    run_id = args.recover_run or deps["run_id"]()
    ctl = Interrupts()

    async def go() -> Dict[str, Any]:
        ctl.task = asyncio.current_task()
        deps["install_signals"](asyncio.get_running_loop(), ctl)
        client = http = None
        try:
            client, db = deps["make_db"](uri, DB_NAME)
            if args.recover_run:
                ctl.mode = "ignore"
                out = await recover(db, run_id)
                if ctl.received:
                    out["interrupt_noted"] = list(ctl.received)
                return out
            http = deps["make_http"](API_ORIGIN)
            return await verify(db, http, email=email, password=password, run_id=run_id, ctl=ctl)
        finally:
            for closer in (getattr(http, "aclose", None), getattr(client, "close", None)):
                try:
                    if closer:
                        res = closer()
                        if asyncio.iscoroutine(res):
                            await res
                except Exception:  # noqa: BLE001
                    pass

    code = EXIT_FAIL
    try:
        result = asyncio.run(go())
        secrets.extend([result.pop("_token", None), result.pop("_refresh", None)])
        summary.update(result)
        if args.recover_run:
            code = EXIT_PASS if result.get("outcome") == "recovered" else EXIT_FAIL
        elif result.get("outcome") == "interrupted":
            code = EXIT_INTERRUPTED
        else:
            code = EXIT_PASS if passed(result) else EXIT_FAIL
    except (KeyboardInterrupt, asyncio.CancelledError):
        summary["outcome"] = (f"interrupted outside the verification; run --recover-run {run_id} "
                              "to revoke any session this run created")
        code = EXIT_INTERRUPTED
    except BaseException as exc:  # noqa: BLE001
        summary.update({"outcome": "failed", "diagnostics": [_diag("setup", exc)],
                        "recovery": f"python scripts/apg_staging_operator_verify.py --recover-run {run_id}"})
    return emit(code)


if __name__ == "__main__":
    sys.exit(main())
