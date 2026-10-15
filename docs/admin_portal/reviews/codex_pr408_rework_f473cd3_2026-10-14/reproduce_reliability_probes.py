#!/usr/bin/env python3
"""Reproduce four PR408 review probes without network or real database access.

Run with the existing review Python environment:
  /Users/rianray/EquineSync-V5/.venv/bin/python reproduce_reliability_probes.py

Requires the reviewed worktree at f473cd3, plus installed pytest and h11.
Imports the PR's existing fakes directly; does not invoke pytest/conftest.
Writes only the adjacent reliability_offline_probes.json (or --output).
All credentials used below are synthetic fixture values.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path
import runpy
import socket
import subprocess
import sys

sys.dont_write_bytecode = True

EXPECTED_HEAD = "f473cd31ed4118f4595926e958f4c4d75d6ee8a5"
DEFAULT_REPO = Path("/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00")


def deny_network(*args, **kwargs):
    raise AssertionError("network and DNS are forbidden in this offline reproduction")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).with_name("reliability_offline_probes.json"))
    args = parser.parse_args()
    head = subprocess.check_output(["git", "-C", str(args.repo), "rev-parse", "HEAD"], text=True).strip()
    if head != EXPECTED_HEAD:
        raise SystemExit(f"Refusing different revision: expected {EXPECTED_HEAD}; found {head}")
    reviewed_files = ["backend/scripts/apg_staging_operator_verify.py",
                      "backend/scripts/apg_p01a_staging_specimens.py",
                      "backend/tests/test_apg_staging_operator_verify.py"]
    subprocess.run(["git", "-C", str(args.repo), "diff", "--exit-code", "HEAD", "--", *reviewed_files],
                   check=True, stdout=subprocess.DEVNULL)

    socket.create_connection = deny_network
    socket.socket.connect = deny_network
    socket.socket.connect_ex = deny_network
    socket.getaddrinfo = deny_network

    t = runpy.run_path(str(args.repo / "backend/tests/test_apg_staging_operator_verify.py"))
    v, DB, HTTP = t["v"], t["FakeDB"], t["FakeHTTP"]

    def run(http, db):
        out = io.StringIO()
        deps = {
            "render_fetch": lambda *a: (t["_service"](), t["_env"]()),
            "render_key": lambda: "rnd_fixture_value",
            "vault_read": lambda field: t["EMAIL"] if field == "username" else t["PASSWORD"],
            "make_db": lambda *a: (None, db),
            "make_http": lambda *a: http,
            "install_signals": lambda *a: None,
        }
        with contextlib.redirect_stdout(out):
            code = v.main([], deps=deps)
        return code, json.loads(out.getvalue()), out.getvalue()

    results = []
    db = DB()
    http = HTTP(db, user={"id": "another-user", "email": t["EMAIL"], "platform_role": "support_admin"})
    code, m, out = run(http, db)
    results.append({
        "probe": "wrong_login_identity_and_role", "exit": code, "outcome": m["outcome"],
        "calls": http.calls, "failed_checks": [c["name"] for c in m["checks"] if c["result"] == "FAIL"],
        "session": m["session"],
    })

    import h11

    class HeaderHTTP(HTTP):
        async def get(self, path, params=None, headers=None):
            self.calls.append("GET " + path)
            # This is the real installed h11 validator, with no transport/socket.
            h11.Request(method="GET", target=path,
                        headers=[("Host", "example.invalid"), ("Authorization", headers["Authorization"])])
            return t["_R"](403, {})

    db = DB()
    secret = "synthetic_access_secret\ninvalid"
    http = HeaderHTTP(db, login=(200, {"token": secret, "refresh_token": "synthetic-refresh",
                                      "user": {"id": t["UID"], "email": t["EMAIL"]}}))
    code, m, out = run(http, db)
    results.append({
        "probe": "actual_h11_header_validation_error",
        "method": "Real installed h11.Request rejects newline in synthetic returned access token; fake HTTP adapter only; no transport created",
        "exit": code, "synthetic_secret_fragment_in_stdout": "synthetic_access_secret" in out,
        "errors": m["errors"], "session": m["session"],
        "active_after": m["after"]["active_refresh_tokens"],
    })

    class ExceptionHTTP(HTTP):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.closed = False

        async def get(self, path, params=None, headers=None):
            self.calls.append("GET " + path)
            raise RuntimeError("synthetic portal failure")

        async def aclose(self):
            self.closed = True

    db = DB(other_tokens=1)
    http = ExceptionHTTP(db)
    code, m, out = run(http, db)
    results.append({
        "probe": "generic_portal_exception_cleanup", "exit": code, "outcome": m["outcome"],
        "calls": http.calls, "session": m["session"],
        "active_before": m["before"]["active_refresh_tokens"],
        "active_after": m["after"]["active_refresh_tokens"],
        "other_token_unchanged": db.refresh_tokens.rows[0]["revoked"] is False,
        "http_closed": http.closed,
    })

    class LostResponseHTTP(HTTP):
        async def post(self, path, json=None, headers=None):
            if path == "/api/auth/login":
                await super().post(path, json, headers)
                raise TimeoutError("response lost after server accepted login")
            return await super().post(path, json, headers)

    db = DB()
    http = LostResponseHTTP(db)
    code, m, out = run(http, db)
    results.append({
        "probe": "issued_login_response_lost", "exit": code, "outcome": m["outcome"],
        "session": m["session"], "active_after": m["after"]["active_refresh_tokens"],
        "calls": http.calls, "failed_checks": [c["name"] for c in m["checks"] if c["result"] == "FAIL"],
    })

    report = {
        "head": head,
        "scope": "Offline direct invocation with existing test fakes; network/DNS entry points blocked; no real credentials or database operations; no source edits",
        "results": results,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"artifact": str(args.output), "probes": len(results), "head": head}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
