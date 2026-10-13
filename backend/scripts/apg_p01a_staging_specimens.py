"""P01-A staging specimens: seed synthetic fixtures, capture Assist responses, clean up.

Packet P01-A (ADM-002) asks for one redacted staging specimen per Assist view
(search, account, horse, facility), plus the denial and missing-reason cases.
This script is the bounded execution contract reviewed before any staging write.

Run model
---------
* Dry run is the default: it validates the target and prints the rows,
  markers and requests it *would* use; it connects to nothing. ``--apply``
  first refuses if any of the run's IDs already exists, then writes, captures
  and always cleans up (``finally``), even when a check or sign-in fails.
* The Founder runs it in their own terminal (this session's staging database
  access is blocked). ``MONGO_URL`` comes from the vault into the environment
  and is never printed. The platform operator's password comes from the
  environment, and a TOTP code, when asked for, is typed by the person at the
  prompt. Nothing secret is written to the evidence file.

Fixtures (all synthetic; every row carries the accepted marker set)
--------------------------------------------------------------------
``fixture_id``, ``fixture_provenance: "apg_synthetic"``,
``population: "synthetic"``, ``created_by_seed: "apg_fixtures"`` and
``apg_run_id: <run>`` are on every user, barn, horse and ticket row.
* **Sentinel targets** (never sign in): ``u-secret`` and ``u-owner`` hold
  SENTINEL-* values in every secret field. ``session_version`` stays an
  integer because a string there is invalid session state.
* **Login actors** (no sentinel fields; valid per-run random passwords, held
  in memory only): ``u-cust`` (horse_owner, another workspace) and
  ``u-badmin`` (Barn Admin of the fixture barn). No fixture gets a platform role.
* **Platform operator:** an EXISTING, controlled staging login with
  super_admin, platform_admin or support_admin (``--operator-email``). The
  script never creates or edits a platform role.

Binding and canary
------------------
``--api-origin`` must be the named staging API. ``--db-name`` is required and
must be repeated in ``--confirm-db-name``; production names are refused. The
API is proven to serve the database just written by a canary: the
run-specific search must return the seeded ``u-secret`` ID. An empty result
fails the run and does not count as secret-exclusion evidence.

Retained, not removed: audit rows written by the API for these reads and
sign-ins (``admin.assist.read.*``, ``auth.login.*``). They are the evidence and
reference only fixture IDs. Removed: exactly the fixture rows created by this
run, matched by ``apg_run_id`` AND ``fixture_provenance`` AND the created IDs.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import secrets
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

ALLOWED_API_HOSTS = {"equinesync-api-app-development.onrender.com"}
REFUSED_DB_NAMES = {"equinesync_production", "equinesync", "equinesync_app"}
MARKERS = {"fixture_provenance": "apg_synthetic", "population": "synthetic", "created_by_seed": "apg_fixtures"}
SENTINEL = "SENTINEL-"
REASON = "APG P01-A staging specimen"
FIXTURE_DOMAIN = "fixtures.equinesync.invalid"
COLLECTIONS = ("users", "barns", "horses", "support_tickets")
SECRET_KEYS = {"password_hash", "mfa_secret", "mfa_pending_secret", "mfa_recovery_hashes", "mfa_trusted_devices",
               "refresh_tokens"}
REQUIRED_ACCOUNT_FIELDS = ("id", "email", "role", "role_status", "account_status", "minor_status", "profile")


class Refused(SystemExit):
    pass


def validate_target(api_origin: str, db_name: str, confirm_db_name: str, mongo_url: Optional[str]) -> None:
    host = urlparse(api_origin).hostname or ""
    if urlparse(api_origin).scheme != "https" or host not in ALLOWED_API_HOSTS:
        raise Refused(f"refused: api origin must be https on {sorted(ALLOWED_API_HOSTS)}")
    if not db_name or db_name != confirm_db_name:
        raise Refused("refused: --db-name and --confirm-db-name must match")
    lowered = db_name.lower()
    if lowered in REFUSED_DB_NAMES or "prod" in lowered:
        raise Refused(f"refused: {db_name!r} looks like production")
    if not mongo_url or not mongo_url.startswith(("mongodb://", "mongodb+srv://")):
        raise Refused("refused: MONGO_URL missing or not a MongoDB URI (value not shown)")


def build_fixtures(run: str, now: str) -> Dict[str, Any]:
    """The rows for one run. Pure; no I/O."""
    def ident(suffix: str) -> str:
        return f"apg-p01a-{run}-{suffix}"

    def mark(row: Dict[str, Any], fixture_id: str) -> Dict[str, Any]:
        return {**row, **MARKERS, "fixture_id": fixture_id, "apg_run_id": run, "created_at": now}

    barn_id, horse_id = ident("b-1"), ident("h-1")
    name = f"APG P01A {run}"

    def sentinel_user(suffix: str, role: str) -> Dict[str, Any]:
        uid = ident(suffix)
        return mark({
            "id": uid, "email": f"{uid}@{FIXTURE_DOMAIN}", "full_name": f"{name} {suffix}", "role": role,
            "role_status": "active", "account_status": "active", "barn_id": barn_id, "workspace": "barn",
            "email_verified": True, "minor_status": "adult", "mfa_enabled": False,
            "profile": {"notes": "synthetic fixture cus_1234567890abcdef"},
            "password_hash": f"{SENTINEL}password_hash-DO-NOT-RETURN",
            "mfa_secret": f"{SENTINEL}mfa_secret-DO-NOT-RETURN",
            "mfa_pending_secret": f"{SENTINEL}mfa_pending_secret-DO-NOT-RETURN",
            "mfa_recovery_hashes": [f"{SENTINEL}mfa_recovery_hashes-DO-NOT-RETURN"],
            "mfa_trusted_devices": [{"hash": f"{SENTINEL}trusted-device-hash-DO-NOT-RETURN", "label": "fixture"}],
            "refresh_tokens": [f"{SENTINEL}refresh_tokens-DO-NOT-RETURN"],
            "session_version": 0,  # an integer: a sentinel string would be invalid session state
        }, uid)

    def login_actor(suffix: str, role: str, barn: str) -> Tuple[Dict[str, Any], str]:
        import bcrypt  # local import: dry runs and tests need no hashing backend
        uid = ident(suffix)
        password = secrets.token_urlsafe(24)
        row = mark({
            "id": uid, "email": f"{uid}@{FIXTURE_DOMAIN}", "full_name": f"{name} {suffix}", "role": role,
            "role_status": "active", "account_status": "active", "barn_id": barn, "workspace": "barn",
            "email_verified": True, "minor_status": "adult", "mfa_enabled": False, "session_version": 0,
            "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
        }, uid)
        return row, password

    return {
        "run": run, "search_term": name, "barn_id": barn_id, "horse_id": horse_id,
        "secret_id": ident("u-secret"),
        "targets": [sentinel_user("u-secret", "trainer"), sentinel_user("u-owner", "horse_owner")],
        "barn": mark({"id": barn_id, "name": f"{name} Barn", "status": "active"}, barn_id),
        "horse": mark({"id": horse_id, "barn_id": barn_id, "name": f"{name} Horse",
                       "primary_owner_id": ident("u-owner"), "trainer_id": ident("u-secret")}, horse_id),
        "ticket": mark({"id": ident("t-1"), "barn_id": barn_id, "status": "new", "title": f"{name} ticket",
                        "submitter_user_id": ident("u-owner")}, ident("t-1")),
        "login_actor_specs": [("u-cust", "horse_owner", ident("w-cust")), ("u-badmin", "admin", barn_id)],
        "make_login_actor": login_actor,
    }


def created_ids(fx: Dict[str, Any], actors: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    return {"users": [r["id"] for r in fx["targets"] + actors], "barns": [fx["barn_id"]],
            "horses": [fx["horse_id"]], "support_tickets": [fx["ticket"]["id"]]}


def cleanup_filter(run: str, ids: List[str]) -> Dict[str, Any]:
    """Only rows this run created: all three conditions must hold."""
    return {"apg_run_id": run, "fixture_provenance": MARKERS["fixture_provenance"], "id": {"$in": list(ids)}}


REDACT_KEYS = {"token", "access_token", "refresh_token", "authorization", "challenge", "set-cookie"}


def redact(obj: Any) -> Any:
    """Evidence redaction: drop anything token-like; bodies hold only synthetic data."""
    if isinstance(obj, dict):
        return {k: ("[redacted]" if k.lower() in REDACT_KEYS else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def evaluate(results: Dict[str, Any], secret_id: str) -> List[Dict[str, Any]]:
    """The pass/fail table. Pure; runs on captured status codes and bodies."""
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "result": "PASS" if ok else "FAIL", "detail": detail})

    search = results.get("search", {})
    ids = [row.get("id") for row in (search.get("body") or []) if isinstance(row, dict)]
    add("search returns the seeded fixture (canary: API serves the seeded database)",
        search.get("status") == 200 and secret_id in ids, f"status={search.get('status')} ids={ids}")
    for view in ("search", "account", "horse", "facility"):
        r = results.get(view, {})
        add(f"{view}: 200 and no sentinel", r.get("status") == 200 and SENTINEL not in json.dumps(r.get("body")),
            f"status={r.get('status')}")
    user = ((results.get("account") or {}).get("body") or {}).get("user") or {}
    missing = [f for f in REQUIRED_ACCOUNT_FIELDS if f not in user]
    add("account: required support fields present", not missing, f"missing={missing}")
    add("account without reason: 422", (results.get("no_reason") or {}).get("status") == 422,
        f"status={(results.get('no_reason') or {}).get('status')}")
    for actor in ("customer", "barn_admin"):
        st = (results.get(f"denied_{actor}") or {}).get("status")
        add(f"{actor} denied on account view: 403", st == 403, f"status={st}")
    return checks


async def _apply(args, fx: Dict[str, Any]) -> Dict[str, Any]:  # pragma: no cover - staging I/O
    import httpx
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=8000)
    db = client[args.db_name]
    actors: List[Dict[str, Any]] = []
    passwords: Dict[str, str] = {}
    for suffix, role, barn in fx["login_actor_specs"]:
        row, pw = fx["make_login_actor"](suffix, role, barn)
        actors.append(row)
        passwords[suffix] = pw
    ids = created_ids(fx, actors)
    evidence: Dict[str, Any] = {"run": fx["run"], "db_name": args.db_name, "api_origin": args.api_origin,
                                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        for coll, coll_ids in ids.items():
            if await db[coll].count_documents({"id": {"$in": coll_ids}}):
                raise Refused(f"refused: an ID for this run already exists in {coll}")
        await db.users.insert_many([dict(r) for r in fx["targets"] + actors])
        await db.barns.insert_one(dict(fx["barn"]))
        await db.horses.insert_one(dict(fx["horse"]))
        await db.support_tickets.insert_one(dict(fx["ticket"]))
        evidence["seeded"] = ids
        async with httpx.AsyncClient(base_url=args.api_origin, timeout=30) as http:
            async def login(email: str, password: str) -> str:
                r = await http.post("/api/auth/login", json={"email": email, "password": password})
                body = r.json()
                if body.get("mfa_required"):
                    code = getpass.getpass("Operator MFA code: ")
                    r = await http.post("/api/auth/mfa/verify", json={"challenge": body["challenge"], "code": code})
                    body = r.json()
                if r.status_code != 200 or not body.get("token"):
                    raise RuntimeError(f"sign-in failed for {email} (status {r.status_code})")
                return body["token"]

            op = await login(args.operator_email, os.environ["APG_OPERATOR_PASSWORD"])
            cust = await login(actors[0]["email"], passwords["u-cust"])
            badmin = await login(actors[1]["email"], passwords["u-badmin"])
            hdr = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
            base = "/api/admin/portal/assist"
            reqs = {
                "search": (op, f"{base}/search", {"q": fx["search_term"]}),
                "account": (op, f"{base}/accounts/{fx['secret_id']}", {"reason": REASON}),
                "horse": (op, f"{base}/horses/{fx['horse_id']}", {"reason": REASON}),
                "facility": (op, f"{base}/facilities/{fx['barn_id']}", {"reason": REASON}),
                "no_reason": (op, f"{base}/accounts/{fx['secret_id']}", {}),
                "denied_customer": (cust, f"{base}/accounts/{fx['secret_id']}", {"reason": REASON}),
                "denied_barn_admin": (badmin, f"{base}/accounts/{fx['secret_id']}", {"reason": REASON}),
            }
            results: Dict[str, Any] = {}
            for key, (tok, path, params) in reqs.items():
                r = await http.get(path, params=params, headers=hdr(tok))
                try:
                    body = r.json()
                except ValueError:
                    body = r.text[:500]
                results[key] = {"status": r.status_code, "path": path, "params": params, "body": redact(body)}
        evidence["results"] = results
        evidence["checks"] = evaluate(results, fx["secret_id"])
        # Sender side effects: rows the app queued for the fixture users while they existed.
        all_user_ids = ids["users"]
        evidence["sender_check"] = {
            "notifications_for_fixture_users": await db.notifications.count_documents(
                {"user_id": {"$in": all_user_ids}}),
            "note": "Also grep the staging Render logs for the fixture domain over started_at..ended_at.",
        }
    finally:
        removed = {}
        for coll, coll_ids in ids.items():
            res = await db[coll].delete_many(cleanup_filter(fx["run"], coll_ids))
            removed[coll] = res.deleted_count
        evidence["cleanup_removed"] = removed
        evidence["ended_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        evidence["retained"] = ("API audit rows for these reads and sign-ins (evidence; fixture IDs only). App-created "
                                "rows such as notifications are counted in sender_check and NOT deleted: the "
                                "script removes only rows it created.")
        client.close()
    return evidence


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--api-origin", required=True)
    p.add_argument("--db-name", required=True)
    p.add_argument("--confirm-db-name", required=True)
    p.add_argument("--operator-email", required=True, help="existing controlled staging SA/PA/SUP login")
    p.add_argument("--evidence-out", required=True, type=Path)
    p.add_argument("--apply", action="store_true", help="write, capture and clean up (default: dry run)")
    args = p.parse_args(argv)
    validate_target(args.api_origin, args.db_name, args.confirm_db_name, os.environ.get("MONGO_URL"))
    run = uuid.uuid4().hex[:8]
    fx = build_fixtures(run, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    plan = {"run": run, "mode": "apply" if args.apply else "dry-run", "api_origin": args.api_origin,
            "db_name": args.db_name, "search_term": fx["search_term"],
            "target_rows": [{k: v for k, v in r.items() if k not in SECRET_KEYS} for r in fx["targets"]],
            "target_secret_fields_holding_sentinels": sorted(SECRET_KEYS & set(fx["targets"][0])),
            "login_actors": [s for s, _r, _b in fx["login_actor_specs"]], "operator": "existing login (email given)",
            "markers": {**MARKERS, "apg_run_id": run}}
    if not args.apply:
        print(json.dumps(plan, indent=1, default=str))
        print("dry run: nothing written. Re-run with --apply after review.")
        return 0
    if "APG_OPERATOR_PASSWORD" not in os.environ:
        raise Refused("refused: APG_OPERATOR_PASSWORD not set in the environment")
    evidence = asyncio.run(_apply(args, fx))
    args.evidence_out.write_text(json.dumps(evidence, indent=1, sort_keys=True, default=str), encoding="utf-8")
    failed = [c for c in evidence.get("checks", []) if c["result"] != "PASS"]
    print(f"evidence written to {args.evidence_out}; checks failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
