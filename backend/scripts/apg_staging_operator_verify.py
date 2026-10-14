"""Verify the demoted Gate D staging operator is denied the admin portal.

Founder decision, 13 Oct 2026: demote the dedicated staging operator
(``UAT_PLATFORM_LOGIN_GATE_D``) on the Gate D app-development service only,
verify its platform role is removed and portal access is denied, and record
the result. This script performs that verification and nothing broader.

What it writes (bounded authentication writes; it is not read-only):

* one sign-in for the dedicated account, which creates one refresh-token
  row and an ``auth.login.success`` audit row;
* one sign-out of exactly that session (``/auth/logout`` with the refresh
  token this run received), which revokes that row and writes an
  ``auth.logout`` audit row. If sign-out does not revoke the row, the row is
  revoked directly by its hash: the same narrow fallback the reviewed capture
  script uses (``_revoke_and_verify``). Never ``logout-all``, never another
  session, never the role.

Pass conditions (every one must hold; anything failed or unknown exits 1):

1. the destination binds to the staging service's own Render configuration
   (reused ``resolve_binding``; a mismatch refuses before any connection, exit 2);
2. before sign-in, the database row for the vault username has the expected
   user id and no platform role;
3. sign-in returns 200 with both an access and a refresh token, no MFA
   challenge, the expected user id and email, and no platform role;
4. ``GET /api/admin/portal/me`` and ``GET /api/admin/portal/assist/search``
   both return exactly 403;
5. this run's refresh token is confirmed revoked (or absent), on normal,
   failed and interrupted exits;
6. afterwards the account still has no platform role and no more active
   refresh tokens than before sign-in.

Interrupts: Ctrl-C, SIGTERM and SIGHUP cancel the run; the cleanup in the
``finally`` block still runs, further interrupts are ignored while it does,
and the exit status is 130. Only a hard kill (SIGKILL) can skip cleanup; the
summary of the next run (or ``apg_staging_operator_sessions.py inspect``)
then shows the remaining active token.

Secrets: the Render API key is read at a hidden prompt; the operator's
username and password come from 1Password (``op``) into memory only. The
printed summary contains statuses, ids and counts: no token, password,
connection string or IP address.

Run from ``backend/``::

    python scripts/apg_staging_operator_verify.py
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apg_p01a_staging_specimens import (  # noqa: E402  (reviewed helpers, reused unchanged)
    Refused,
    _err,
    _make_db,
    _make_http,
    _render_fetch,
    _revoke_and_verify,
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
PORTAL_PROBES = (("portal_me", "/api/admin/portal/me", None),
                 ("assist_search", "/api/admin/portal/assist/search", {"q": "x"}))

EXIT_PASS, EXIT_FAIL, EXIT_REFUSED, EXIT_INTERRUPTED = 0, 1, 2, 130


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _account_state(db, email: str) -> Dict[str, Any]:
    row = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "platform_role": 1})
    if not row:
        return {"found": False}
    active = await db.refresh_tokens.count_documents({"user_id": row.get("id"), "revoked": {"$ne": True}})
    return {"found": True, "user_id": row.get("id"), "platform_role": row.get("platform_role") or None,
            "active_refresh_tokens": active}


def _check(m: Dict[str, Any], name: str, ok: bool, detail: Any = "") -> bool:
    m["checks"].append({"name": name, "result": "PASS" if ok else "FAIL", "detail": detail})
    return ok


async def verify(db, http, *, email: str, password: str) -> Dict[str, Any]:
    """Run the verification. Always returns a summary, including after cancellation (cleanup runs first)."""
    m: Dict[str, Any] = {"started_at": _now(), "checks": [], "errors": [], "session": None}
    sessions: List[tuple] = []
    try:
        before = await _account_state(db, email)
        m["before"] = before
        if not (_check(m, "preflight_account_identity", before.get("found") and
                       before.get("user_id") == EXPECTED_USER_ID, before.get("user_id"))
                and _check(m, "preflight_no_platform_role", before.get("platform_role") is None,
                           before.get("platform_role"))):
            m["outcome"] = "failed_preflight"
            return m

        r = await http.post("/api/auth/login", json={"email": email, "password": password})
        try:
            b = r.json()
        except ValueError:
            b = {}
        b = b if isinstance(b, dict) else {}
        token, refresh = b.get("token") or "", b.get("refresh_token") or ""
        if token or refresh:
            # Registered before any check, so a later failure or interrupt still revokes it.
            sessions.append(("operator", token, refresh))
        user = b.get("user") if isinstance(b.get("user"), dict) else {}
        login_ok = all([
            _check(m, "login_http_200", r.status_code == 200, r.status_code),
            _check(m, "login_no_mfa_challenge", not b.get("mfa_required")),
            _check(m, "login_access_token_present", bool(token)),
            _check(m, "login_refresh_token_present", bool(refresh)),
            _check(m, "login_user_id", user.get("id") == EXPECTED_USER_ID, user.get("id")),
            _check(m, "login_user_email", (user.get("email") or "").lower() == EXPECTED_EMAIL),
            _check(m, "login_no_platform_role", not user.get("platform_role"), user.get("platform_role")),
        ])
        if not token:
            m["outcome"] = "failed_login"
            return m
        for name, path, params in PORTAL_PROBES:
            pr = await http.get(path, params=params, headers={"Authorization": f"Bearer {token}"})
            _check(m, f"{name}_http_403", pr.status_code == 403, pr.status_code)
            if 200 <= pr.status_code < 300:
                m["unexpected_portal_access"] = True
        m["outcome"] = "probed" if login_ok else "failed_login"
    except asyncio.CancelledError:
        m["outcome"] = "interrupted"
    except Exception as exc:  # noqa: BLE001
        m["outcome"] = "failed"
        m["errors"].append({"phase": "primary", **_err(exc)})
    finally:
        _ignore_interrupts()
        rev_errors: List[Dict[str, Any]] = []
        try:
            recs = await _revoke_and_verify(db, http, sessions, rev_errors)
        except BaseException as exc:  # noqa: BLE001
            recs = [{"actor": "operator", "state": "unknown"}]
            rev_errors.append({"phase": "revoke", **_err(exc)})
        if sessions:
            m["session"] = recs[0] if recs else {"state": "unknown"}
            _check(m, "logout_http_200", (recs[0] if recs else {}).get("logout_http") == 200,
                   (recs[0] if recs else {}).get("logout_http"))
            _check(m, "session_revoked", (recs[0] if recs else {}).get("state") == "confirmed",
                   (recs[0] if recs else {}).get("state"))
            if sessions[0][2]:
                try:
                    row = await db.refresh_tokens.find_one({"token_hash": _token_hash(sessions[0][2])},
                                                           {"_id": 0, "user_id": 1})
                    _check(m, "revoked_row_belongs_to_operator",
                           row is None or row.get("user_id") == EXPECTED_USER_ID)
                except Exception as exc:  # noqa: BLE001
                    rev_errors.append({"phase": "row_owner", **_err(exc)})
                    _check(m, "revoked_row_belongs_to_operator", False, "unknown")
        m["errors"].extend({"phase": "session_revocation", **e} for e in rev_errors)
        try:
            after = await _account_state(db, email)
            m["after"] = after
            _check(m, "after_no_platform_role", after.get("found") and after.get("platform_role") is None,
                   after.get("platform_role"))
            _check(m, "after_no_new_active_sessions",
                   after.get("active_refresh_tokens", 1 << 30) <= (m.get("before") or {}).get(
                       "active_refresh_tokens", -1),
                   {"before": (m.get("before") or {}).get("active_refresh_tokens"),
                    "after": after.get("active_refresh_tokens")})
        except Exception as exc:  # noqa: BLE001
            m["errors"].append({"phase": "after", **_err(exc)})
            _check(m, "after_state_read", False, "unknown")
        m["finished_at"] = _now()
    return m


def passed(m: Dict[str, Any]) -> bool:
    names = {c["name"] for c in m.get("checks", [])}
    required = {"preflight_account_identity", "preflight_no_platform_role", "login_http_200",
                "login_access_token_present", "login_refresh_token_present", "login_user_id",
                "login_no_platform_role", "portal_me_http_403", "assist_search_http_403", "logout_http_200",
                "session_revoked",
                "after_no_platform_role", "after_no_new_active_sessions"}
    return bool(m.get("outcome") == "probed" and required <= names and not m.get("errors")
                and all(c["result"] == "PASS" for c in m["checks"]))


_IGNORE_HOOK: List[Callable[[], None]] = []


def _ignore_interrupts() -> None:
    for hook in _IGNORE_HOOK:
        hook()


def _install_signals(loop, task) -> None:  # pragma: no cover - exercised by hand
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, task.cancel)

    def ignore() -> None:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(sig, lambda: print("cleanup in progress; interrupt ignored", file=sys.stderr))
    _IGNORE_HOOK[:] = [ignore]


def _vault_read(field: str) -> str:  # pragma: no cover - external tool
    args = ["op", "item", "get", VAULT_ITEM, "--vault", VAULT, "--fields", f"label={field}"]
    if field == "password":
        args.append("--reveal")
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return out.rstrip("\n")


def main(argv: Optional[List[str]] = None, deps: Optional[Dict[str, Callable]] = None) -> int:
    deps = {"render_fetch": _render_fetch, "make_db": _make_db, "make_http": _make_http,
            "render_key": lambda: getpass.getpass("Render API key (hidden): "),
            "vault_read": _vault_read, "install_signals": _install_signals, **(deps or {})}
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    summary: Dict[str, Any] = {"service_id": SERVICE_ID, "db_name": DB_NAME, "api_origin": API_ORIGIN}

    api_key = ""
    try:
        api_key = deps["render_key"]().strip()
        if not api_key:
            raise Refused("no Render API key given")
        service, env_vars = deps["render_fetch"](SERVICE_ID, api_key)
        uri, binding = resolve_binding(API_ORIGIN, DB_NAME, service, env_vars, None)
        summary["binding"] = binding
        email = deps["vault_read"]("username").strip().lower()
        password = deps["vault_read"]("password")
        if email != EXPECTED_EMAIL or not password:
            raise Refused(f"vault item {VAULT_ITEM} does not hold the dedicated operator login")
    except BaseException as exc:  # noqa: BLE001 - refusal, transport failure or interrupt before sign-in
        msg = str(exc) if isinstance(exc, Refused) else f"{type(exc).__name__} before any sign-in"
        summary.update({"outcome": "refused", "reason": msg.replace(api_key, "[redacted]") if api_key else msg,
                        "passed": False})
        print(json.dumps(summary, indent=1, default=str))
        return EXIT_INTERRUPTED if isinstance(exc, KeyboardInterrupt) else EXIT_REFUSED

    async def go() -> Dict[str, Any]:
        deps["install_signals"](asyncio.get_running_loop(), asyncio.current_task())
        client = http = None
        try:
            client, db = deps["make_db"](uri, DB_NAME)
            http = deps["make_http"](API_ORIGIN)
            return await verify(db, http, email=email, password=password)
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
        summary.update(asyncio.run(go()))
        if summary.get("outcome") == "interrupted":
            code = EXIT_INTERRUPTED
        else:
            code = EXIT_PASS if passed(summary) else EXIT_FAIL
    except (KeyboardInterrupt, asyncio.CancelledError):
        summary["outcome"] = "interrupted outside the verification; check sessions with sessions.py inspect"
        code = EXIT_INTERRUPTED
    except Exception as exc:  # noqa: BLE001
        summary.update({"outcome": "failed", "errors": [{"phase": "setup", **_err(exc)}]})
    finally:
        _IGNORE_HOOK.clear()
    summary["passed"] = code == EXIT_PASS
    print(json.dumps(summary, indent=1, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
