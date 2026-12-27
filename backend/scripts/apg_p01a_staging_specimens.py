"""P01-A staging specimens: seed synthetic fixtures, capture Assist responses, clean up.

Packet P01-A (ADM-002) asks for one redacted staging specimen per Assist view
(search, account, horse, facility), plus the denial and missing-reason cases.
This script is the bounded execution contract; Codex reviews it before any
``--apply``.

Safety order (each step fails closed and nothing is written before step 4):
1. Static checks: the API origin must be the named staging host; the database
   name must be confirmed and must not look like production; the evidence
   file must not exist and its directory must be writable.
2. Destination binding (R-D02a): the staging service's own Render
   configuration is authoritative. The service is fetched with
   ``RENDER_API_KEY``, and its public URL must equal ``--api-origin``. Its
   ``MONGO_URL`` hosts and ``DB_NAME`` define the destination. A locally
   supplied ``MONGO_URL``, if given, must address the same hosts, and
   ``--db-name`` must equal the service's ``DB_NAME``. Missing identity means
   refusal. URIs and credentials are never printed or stored; evidence
   records only a short host fingerprint.
3. Collision preflight (read-only, R-D02b): if any planned ID exists, the run
   stops with zero writes and zero deletes.
4. Seed one document at a time. Only documents this invocation actually
   inserted are owned and cleaned up, including after a partial failure.
5. Sign in, capture, evaluate the RAW responses (R-D02e), then read back the
   audit rows through the API (scoped to this run's window).
6. Revoke only the sessions this run created (``/auth/logout`` with each
   refresh token it received). Delete refresh-token rows of the fixture
   users, who are owned by this run. Never touch the operator's other sessions.
7. Cleanup (R-D02c): each owned collection is attempted independently;
   removed and residual counts are recorded; primary and cleanup errors are
   kept apart; the client is closed in an outer finalizer.
8. A sanitized manifest is written on every path, including refusal and
   failure. The exit status is 0 only when every check passed, cleanup left
   no residue and no error occurred.

The Founder runs ``--apply`` in their own terminal: ``RENDER_API_KEY`` (and
optionally ``MONGO_URL``) from the vault in the environment, the operator's
password in ``APG_OPERATOR_PASSWORD``, and an MFA code typed at the prompt.
Nothing secret goes into chat, logs or evidence.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import json
import os
import secrets
import sys
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

ALLOWED_API_HOSTS = {"equinesync-api-app-development.onrender.com"}
REFUSED_DB_NAMES = {"equinesync_production", "equinesync", "equinesync_app"}
MARKERS = {"fixture_provenance": "apg_synthetic", "population": "synthetic", "created_by_seed": "apg_fixtures"}
SENTINEL = "SENTINEL-"
REASON = "APG P01-A staging specimen"
FIXTURE_DOMAIN = "fixtures.equinesync.invalid"
SEED_ORDER = ("users", "barns", "horses", "support_tickets")
REQUIRED_ACCOUNT_FIELDS = ("id", "email", "role", "role_status", "account_status", "minor_status", "profile")
SECRET_KEYS = {"password_hash", "mfa_secret", "mfa_pending_secret", "mfa_recovery_hashes", "mfa_trusted_devices",
               "refresh_tokens"}
# Keys that must never appear in any Assist response, at any depth. A superset of
# core.helpers.USER_SECRET_FIELDS and core.platform_assist.SENSITIVE_KEYS (pinned by a test).
FORBIDDEN_RESPONSE_KEYS = frozenset({
    "password", "password_hash", "token", "access_token", "refresh_token", "refresh_tokens", "jwt",
    "stripe_secret_key", "stripe_webhook_secret", "client_secret", "api_key", "mfa_secret", "totp_secret",
    "reset_token", "verification_token", "subscription_id", "mfa_pending_secret", "mfa_recovery_hashes",
    "mfa_trusted_devices", "session_version", "password_reset_session_version", "hash", "_id", "_editor_command_proofs",
    "_google_account_key", "_google_link_generation",
    "_privileged_session",  # P01-D (D-03): the per-request verdict is never serialised
    "provider_brought_in", "invited_via_grant_id",  # founder 21m: how a provider was brought in, kept server-side
    "signup_consent",  # #1587: the agreement receipt and the IP it holds
    "terms_acceptance",  # #1587 PR 5a: an agreement given at sign-in, and its IP
    # #1588: agreements to the emergency vet Authorization Record disclaimer, and their IP
    "emergency_vet_disclaimer_full", "emergency_vet_disclaimer_short",
    "assistant_permission",  # FD-2026-12-18-01 step 1d-2: the permission for the AI assistant
    "_terms_linked_age",  # #1587: a linked profile's age, read for one request and never returned
})
EVIDENCE_REDACT_KEYS = {"token", "access_token", "refresh_token", "authorization", "challenge", "set-cookie"}


class Refused(Exception):
    """A pre-mutation refusal: nothing has been written."""


# ---------------------------------------------------------------------------
# Static and destination checks (pure)
# ---------------------------------------------------------------------------

def validate_static(api_origin: str, db_name: str, confirm_db_name: str, evidence_out: Path) -> None:
    host = urlparse(api_origin).hostname or ""
    if urlparse(api_origin).scheme != "https" or host not in ALLOWED_API_HOSTS:
        raise Refused(f"api origin must be https on {sorted(ALLOWED_API_HOSTS)}")
    if not db_name or db_name != confirm_db_name:
        raise Refused("--db-name and --confirm-db-name must match")
    if db_name.lower() in REFUSED_DB_NAMES or "prod" in db_name.lower():
        raise Refused(f"database {db_name!r} looks like production")
    if evidence_out.exists():
        raise Refused("evidence file already exists; choose a new path")
    parent = evidence_out.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK):
        raise Refused("evidence directory does not exist or is not writable")


def mongo_hosts(uri: Optional[str]) -> frozenset:
    """Host:port set of a MongoDB URI, without credentials. Empty when not a MongoDB URI."""
    if not uri or not uri.startswith(("mongodb://", "mongodb+srv://")):
        return frozenset()
    netloc = uri.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0]
    netloc = netloc.rsplit("@", 1)[-1]
    return frozenset(h.strip().lower() for h in netloc.split(",") if h.strip())


def fingerprint(hosts: frozenset) -> str:
    return hashlib.sha256(",".join(sorted(hosts)).encode()).hexdigest()[:12]


def resolve_binding(api_origin: str, db_name: str, service: Optional[Dict[str, Any]],
                    env_vars: Optional[List[Dict[str, Any]]], local_uri: Optional[str]) -> Tuple[str, Dict[str, Any]]:
    """Return (uri to use, sanitized binding record) or raise Refused. No I/O."""
    if not service or not isinstance(env_vars, list):
        raise Refused("staging service identity unavailable (Render service or env vars missing)")
    svc_url = ((service.get("serviceDetails") or {}).get("url") or "").rstrip("/")
    if (urlparse(svc_url).hostname or "") != (urlparse(api_origin).hostname or ""):
        raise Refused("the Render service's URL does not match --api-origin")
    env = {}
    for item in env_vars:
        var = item.get("envVar", item) if isinstance(item, dict) else {}
        if isinstance(var, dict) and var.get("key"):
            env[var["key"]] = var.get("value")
    svc_uri, svc_db = env.get("MONGO_URL"), env.get("DB_NAME")
    svc_hosts = mongo_hosts(svc_uri)
    if not svc_hosts or not svc_db:
        raise Refused("the staging service does not expose MONGO_URL and DB_NAME (identity missing)")
    if svc_db != db_name:
        raise Refused("--db-name does not equal the staging service's DB_NAME")
    if svc_db.lower() in REFUSED_DB_NAMES or "prod" in svc_db.lower():
        raise Refused("the staging service's DB_NAME looks like production")
    if local_uri is not None and mongo_hosts(local_uri) != svc_hosts:
        raise Refused("local MONGO_URL does not address the staging service's database hosts")
    return (local_uri or svc_uri), {"service_id": service.get("id"), "service_name": service.get("name"),
                                    "service_url": svc_url, "db_name": svc_db,
                                    "mongo_host_fingerprint": fingerprint(svc_hosts),
                                    "local_uri_supplied": local_uri is not None}


# ---------------------------------------------------------------------------
# Fixtures (pure)
# ---------------------------------------------------------------------------

def build_fixtures(run: str, now: str, hasher: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    def ident(suffix: str) -> str:
        return f"apg-p01a-{run}-{suffix}"

    def mark(row: Dict[str, Any], fixture_id: str) -> Dict[str, Any]:
        return {**row, **MARKERS, "fixture_id": fixture_id, "apg_run_id": run, "created_at": now}

    if hasher is None:
        import bcrypt  # local import keeps dry runs light

        def hasher(pw: str) -> str:
            return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()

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
            "session_version": 0,  # an integer (valid state); its presence in a response is still a leak
        }, uid)

    actors, passwords = [], {}
    for suffix, role, barn in (("u-cust", "horse_owner", ident("w-cust")), ("u-badmin", "admin", barn_id)):
        uid = ident(suffix)
        pw = secrets.token_urlsafe(24)
        passwords[uid] = pw
        actors.append(mark({
            "id": uid, "email": f"{uid}@{FIXTURE_DOMAIN}", "full_name": f"{name} {suffix}", "role": role,
            "role_status": "active", "account_status": "active", "barn_id": barn, "workspace": "barn",
            "email_verified": True, "minor_status": "adult", "mfa_enabled": False, "session_version": 0,
            "password_hash": hasher(pw),
        }, uid))
    targets = [sentinel_user("u-secret", "trainer"), sentinel_user("u-owner", "horse_owner")]
    rows = {
        "users": targets + actors,
        "barns": [mark({"id": barn_id, "name": f"{name} Barn", "status": "active"}, barn_id)],
        "horses": [mark({"id": horse_id, "barn_id": barn_id, "name": f"{name} Horse",
                         "primary_owner_id": ident("u-owner"), "trainer_id": ident("u-secret")}, horse_id)],
        "support_tickets": [mark({"id": ident("t-1"), "barn_id": barn_id, "status": "new",
                                  "title": f"{name} ticket", "submitter_user_id": ident("u-owner")}, ident("t-1"))],
    }
    return {"run": run, "search_term": name, "rows": rows, "passwords": passwords,
            "ids": {"secret": ident("u-secret"), "owner": ident("u-owner"), "cust": ident("u-cust"),
                    "badmin": ident("u-badmin"), "barn": barn_id, "horse": horse_id}}


def owned_filter(run: str, ids: List[str]) -> Dict[str, Any]:
    return {"apg_run_id": run, "fixture_provenance": MARKERS["fixture_provenance"], "id": {"$in": list(ids)}}


# ---------------------------------------------------------------------------
# Evaluation of RAW responses (pure), then sanitization for evidence
# ---------------------------------------------------------------------------

def forbidden_paths(obj: Any, path: str = "") -> List[str]:
    """Every path where a forbidden key or a sentinel value occurs, at any depth."""
    hits: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            if str(k).lower() in FORBIDDEN_RESPONSE_KEYS:
                hits.append(p)
            hits.extend(forbidden_paths(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits.extend(forbidden_paths(v, f"{path}[{i}]"))
    elif isinstance(obj, str) and SENTINEL in obj:
        hits.append(f"{path} (sentinel value)")
    return hits


def evaluate(raw: Dict[str, Any], ids: Dict[str, str]) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any = "") -> None:
        checks.append({"check": name, "result": "PASS" if ok else "FAIL", "detail": detail})

    def body(key: str) -> Any:
        return (raw.get(key) or {}).get("body")

    def status(key: str) -> Any:
        return (raw.get(key) or {}).get("status")

    def as_dict(v: Any) -> Dict[str, Any]:
        return v if isinstance(v, dict) else {}

    for view in ("search", "account", "horse", "facility"):
        leaks = forbidden_paths(body(view))
        add(f"{view}: 200 and no forbidden field or sentinel (raw response)", status(view) == 200 and not leaks,
            {"status": status(view), "forbidden_paths": leaks})
    items = as_dict(body("search")).get("items")
    item_ids = [i.get("id") for i in items if isinstance(i, dict)] if isinstance(items, list) else None
    add("search envelope has items[] containing the seeded fixture (canary)",
        isinstance(item_ids, list) and ids["secret"] in item_ids, {"item_ids": item_ids})
    a = as_dict(body("account"))
    user = as_dict(a.get("user"))
    missing = [f for f in REQUIRED_ACCOUNT_FIELDS if f not in user]
    add("account: the seeded user, with required support fields", user.get("id") == ids["secret"] and not missing,
        {"user_id": user.get("id"), "missing": missing})
    shapes = {"memberships": isinstance(a.get("memberships"), list),
              "horses": isinstance(as_dict(a.get("horses")).get("owned"), list),
              "support_tickets": isinstance(a.get("support_tickets"), list),
              "recent_audit": isinstance(a.get("recent_audit"), list)}
    add("account: support collections present", all(shapes.values()), shapes)
    notes = as_dict(user.get("profile")).get("notes")
    add("account: profile.notes present with the Stripe-shaped id redacted",
        isinstance(notes, str) and "[stripe_id_redacted]" in notes and "cus_" not in notes, {"notes": notes})
    h = as_dict(body("horse"))
    got = {"horse": as_dict(h.get("horse")).get("id"), "trainer": as_dict(h.get("trainer")).get("id"),
           "owner": as_dict(h.get("owner")).get("id")}
    add("horse: the seeded horse, its trainer and owner",
        got == {"horse": ids["horse"], "trainer": ids["secret"], "owner": ids["owner"]}, got)
    f = as_dict(body("facility"))
    member_ids = [m.get("id") for m in (f.get("members") or []) if isinstance(m, dict)]
    add("facility: the seeded barn, with both target users as members",
        as_dict(f.get("facility")).get("id") == ids["barn"] and {ids["secret"], ids["owner"]} <= set(member_ids),
        {"facility": as_dict(f.get("facility")).get("id"), "member_ids": member_ids})
    add("account without reason: 422", status("no_reason") == 422, {"status": status("no_reason")})
    for actor in ("customer", "barn_admin"):
        add(f"{actor} denied on account view: 403", status(f"denied_{actor}") == 403,
            {"status": status(f"denied_{actor}")})
    return checks


def sanitize(obj: Any) -> Any:
    """For stored evidence only (after evaluation): no tokens, forbidden values or sentinels."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in EVIDENCE_REDACT_KEYS:
                out[k] = "[redacted]"
            elif kl in FORBIDDEN_RESPONSE_KEYS:
                out[k] = "[forbidden field present: value removed]"
            else:
                out[k] = sanitize(v)
        return out
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    if isinstance(obj, str) and SENTINEL in obj:
        return "[sentinel value removed]"
    return obj


# ---------------------------------------------------------------------------
# Orchestration (injectable db/http for tests)
# ---------------------------------------------------------------------------

def _err(exc: BaseException) -> Dict[str, str]:
    return {"type": type(exc).__name__, "message": str(exc)[:300]}


async def orchestrate(db, http, fx: Dict[str, Any], *, operator_email: str, operator_password: str,
                      mfa_prompt: Callable[[], str], now: Callable[[], str]) -> Dict[str, Any]:
    run = fx["run"]
    m: Dict[str, Any] = {"run": run, "started_at": now(), "outcome": "started", "owned": {c: [] for c in SEED_ORDER},
                         "errors": {"primary": None, "cleanup": [], "session_revocation": []}}
    planned = {c: [r["id"] for r in fx["rows"][c]] for c in SEED_ORDER}
    # 3. collision preflight: read-only; a hit stops the run with nothing written or deleted
    for coll, ids in planned.items():
        if await db[coll].count_documents({"id": {"$in": ids}}):
            m["outcome"] = "refused_collision"
            m["errors"]["primary"] = {"type": "Refused", "message": f"planned id already exists in {coll}"}
            m["ended_at"] = now()
            return m
    sessions: List[Tuple[str, str, str]] = []  # (actor label, access token, refresh token) created by this run
    inserts = {c: {"attempted": [], "confirmed": [], "uncertain": []} for c in SEED_ORDER}
    m["inserts"] = inserts
    try:
        # 4. seed one document at a time. The id (unique to this invocation via the run id) is recorded
        #    as attempted BEFORE the write; a raised insert is "uncertain" (it may have been applied
        #    before its acknowledgement failed) and is reconciled before cleanup is reported.
        for coll in SEED_ORDER:
            for row in fx["rows"][coll]:
                inserts[coll]["attempted"].append(row["id"])
                try:
                    await db[coll].insert_one(dict(row))
                except BaseException:
                    inserts[coll]["uncertain"].append(row["id"])
                    raise
                inserts[coll]["confirmed"].append(row["id"])
                m["owned"][coll].append(row["id"])

        async def login(email: str, password: str, *, allow_mfa: bool) -> str:
            r = await http.post("/api/auth/login", json={"email": email, "password": password})
            b = r.json() if r.status_code < 500 else {}
            if allow_mfa and isinstance(b, dict) and b.get("mfa_required"):
                r = await http.post("/api/auth/mfa/verify",
                                    json={"challenge": b.get("challenge"), "code": mfa_prompt()})
                b = r.json() if r.status_code < 500 else {}
            if r.status_code != 200 or not isinstance(b, dict) or not b.get("token"):
                raise RuntimeError(f"sign-in failed (status {r.status_code})")
            sessions.append((label, b["token"], b.get("refresh_token") or ""))
            return b["token"]

        label = "operator"
        op = await login(operator_email, operator_password, allow_mfa=True)
        label = "customer"
        cust = await login(f"{fx['ids']['cust']}@{FIXTURE_DOMAIN}", fx["passwords"][fx["ids"]["cust"]],
                           allow_mfa=False)
        label = "barn_admin"
        badmin = await login(f"{fx['ids']['badmin']}@{FIXTURE_DOMAIN}", fx["passwords"][fx["ids"]["badmin"]],
                             allow_mfa=False)
        base, ids = "/api/admin/portal/assist", fx["ids"]
        reqs = {
            "search": (op, f"{base}/search", {"q": fx["search_term"]}),
            "account": (op, f"{base}/accounts/{ids['secret']}", {"reason": REASON}),
            "horse": (op, f"{base}/horses/{ids['horse']}", {"reason": REASON}),
            "facility": (op, f"{base}/facilities/{ids['barn']}", {"reason": REASON}),
            "no_reason": (op, f"{base}/accounts/{ids['secret']}", {}),
            "denied_customer": (cust, f"{base}/accounts/{ids['secret']}", {"reason": REASON}),
            "denied_barn_admin": (badmin, f"{base}/accounts/{ids['secret']}", {"reason": REASON}),
        }
        raw: Dict[str, Any] = {}
        for key, (tok, path, params) in reqs.items():
            r = await http.get(path, params=params, headers={"Authorization": f"Bearer {tok}"})
            try:
                b = r.json()
            except ValueError:
                b = {"_non_json": True}
            raw[key] = {"status": r.status_code, "path": path, "params": params, "body": b}
        m["checks"] = evaluate(raw, ids)                      # RAW responses, in memory
        m["responses"] = sanitize(raw)                          # only sanitized copies are kept
        try:
            r = await http.get("/api/admin/portal/audit-logs",
                               params={"action_prefix": "admin.assist.read.", "from_ts": m["started_at"],
                                       "limit": 100},
                               headers={"Authorization": f"Bearer {op}"})
            rows = (r.json() or {}).get("items") if r.status_code == 200 else None
            m["audit_readback"] = ({"source": "API readback, rows visible to the operator, since started_at",
                                    "actions": sorted(str(x.get("action")) for x in rows if isinstance(x, dict))}
                                   if isinstance(rows, list) else {"status": "unverified", "http": r.status_code})
        except Exception as exc:  # noqa: BLE001
            m["audit_readback"] = {"status": "unverified", "error": _err(exc)}
        m["outcome"] = "captured"
    except BaseException as exc:  # noqa: BLE001 - includes KeyboardInterrupt at the MFA prompt
        interrupted = isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError, SystemExit))
        m["outcome"] = "interrupted" if interrupted else "failed"
        m["errors"]["primary"] = _err(exc)
    finally:
        # 6. revoke and VERIFY only the sessions this run created (R-S01). /auth/logout can return
        #    200 after a caught revocation error, so the run's own refresh-token row is read back by
        #    hash (in memory only; never stored) and must be revoked or absent.
        m["sessions"] = await _revoke_and_verify(db, http, sessions, m["errors"]["session_revocation"])
        # 7. reconcile uncertain inserts, then clean up every collection independently
        reconciliation: Dict[str, Dict[str, str]] = {}
        for coll in SEED_ORDER:
            for doc_id in inserts[coll]["uncertain"]:
                try:
                    present = await db[coll].count_documents(owned_filter(run, [doc_id]))
                    reconciliation.setdefault(coll, {})[doc_id] = "present" if present else "absent"
                    if present:
                        m["owned"][coll].append(doc_id)
                except Exception as exc:  # noqa: BLE001
                    reconciliation.setdefault(coll, {})[doc_id] = "unknown"
                    m["errors"]["cleanup"].append({"collection": coll, "phase": "reconcile", **_err(exc)})
        m["insert_reconciliation"] = reconciliation
        removed: Dict[str, Any] = {}
        residual: Dict[str, Any] = {}
        for coll in SEED_ORDER:
            # Demonstrably owned rows, plus rows whose insert could not be reconciled. The filter needs
            # this invocation's run id: the preflight proved no row with these ids existed before.
            unknown_ids = [i for i, st in reconciliation.get(coll, {}).items() if st == "unknown"]
            owned = m["owned"][coll] + unknown_ids
            if not owned:
                removed[coll], residual[coll] = 0, 0
                continue
            try:
                removed[coll] = (await db[coll].delete_many(owned_filter(run, owned))).deleted_count
            except Exception as exc:  # noqa: BLE001
                removed[coll] = "unknown"
                m["errors"]["cleanup"].append({"collection": coll, **_err(exc)})
            try:
                residual[coll] = await db[coll].count_documents(owned_filter(run, owned))
            except Exception as exc:  # noqa: BLE001
                residual[coll] = "unknown"
                m["errors"]["cleanup"].append({"collection": coll, "phase": "residual-count", **_err(exc)})
        fixture_users = m["owned"]["users"]
        if fixture_users:
            try:
                removed["refresh_tokens(fixture users)"] = (await db.refresh_tokens.delete_many(
                    {"user_id": {"$in": fixture_users}})).deleted_count
            except Exception as exc:  # noqa: BLE001
                removed["refresh_tokens(fixture users)"] = "unknown"
                m["errors"]["cleanup"].append({"collection": "refresh_tokens", **_err(exc)})
            try:
                m["sender_check"] = {"notifications_for_fixture_users": await db.notifications.count_documents(
                    {"user_id": {"$in": fixture_users}}), "runtime_log_grep": "pending (operator)"}
            except Exception as exc:  # noqa: BLE001
                m["sender_check"] = {"status": "unverified", "error": _err(exc)}
        m["cleanup"] = {"removed": removed, "residual": residual,
                        "recovery_filter": {"apg_run_id": run, "fixture_provenance": MARKERS["fixture_provenance"],
                                            "collections": {c: inserts[c]["attempted"] for c in SEED_ORDER
                                                            if inserts[c]["attempted"]}}}
        m["ended_at"] = now()
    return m


def _token_hash(raw: str) -> str:
    # Same digest as auth_security._hash_token; computed in memory, never written to evidence.
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _revoke_and_verify(db, http, sessions, errors: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for label, access, refresh in sessions:
        rec: Dict[str, Any] = {"actor": label, "attempted": bool(refresh)}
        if not refresh:
            rec["state"] = "unknown"
            rec["detail"] = "no refresh token was returned at sign-in"
            out.append(rec)
            continue
        try:
            r = await http.post("/api/auth/logout", json={"refresh_token": refresh},
                                headers={"Authorization": f"Bearer {access}"})
            rec["logout_http"] = r.status_code
        except Exception as exc:  # noqa: BLE001
            rec["logout_http"] = "error"
            errors.append({"actor": label, **_err(exc)})
        th = _token_hash(refresh)
        try:
            row = await db.refresh_tokens.find_one({"token_hash": th}, {"_id": 0, "revoked": 1})
            if row is None or row.get("revoked"):
                rec["state"], rec["method"] = "confirmed", "logout"
            else:
                # Logout did not take effect: revoke exactly this run's row (what logout would have done).
                await db.refresh_tokens.update_one({"token_hash": th}, {"$set": {"revoked": True}})
                row = await db.refresh_tokens.find_one({"token_hash": th}, {"_id": 0, "revoked": 1})
                ok = row is None or bool(row.get("revoked"))
                rec["state"] = "confirmed" if ok else "failed"
                rec["method"] = "direct revocation of this run's row after logout did not revoke it"
        except Exception as exc:  # noqa: BLE001
            rec["state"] = "unknown"
            errors.append({"actor": label, "phase": "verify", **_err(exc)})
        out.append(rec)
    return out


def run_passed(m: Dict[str, Any]) -> bool:
    checks = m.get("checks") or []
    residual = (m.get("cleanup") or {}).get("residual") or {}
    errors = m.get("errors") or {}
    sessions = m.get("sessions") or []
    return bool(m.get("outcome") == "captured" and checks and all(c["result"] == "PASS" for c in checks)
                and all(v == 0 for v in residual.values()) and not errors.get("cleanup")
                and not errors.get("primary") and not errors.get("session_revocation")
                and len(sessions) == 3 and all(x.get("state") == "confirmed" for x in sessions))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _render_fetch(service_id: str, api_key: str):  # pragma: no cover - network
    import httpx
    h = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    with httpx.Client(base_url="https://api.render.com/v1", headers=h, timeout=20) as c:
        svc = c.get(f"/services/{service_id}")
        env = c.get(f"/services/{service_id}/env-vars", params={"limit": 100})
        return (svc.json() if svc.status_code == 200 else None), (env.json() if env.status_code == 200 else None)


def _make_db(uri: str, db_name: str):  # pragma: no cover - network
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)
    return client, client[db_name]


def _make_http(api_origin: str):  # pragma: no cover - network
    import httpx
    return httpx.AsyncClient(base_url=api_origin, timeout=30)


def _write(path: Path, manifest: Dict[str, Any]) -> None:
    path.write_text(json.dumps(sanitize(manifest), indent=1, sort_keys=True, default=str), encoding="utf-8")


def main(argv: Optional[List[str]] = None, deps: Optional[Dict[str, Callable]] = None) -> int:
    deps = {"render_fetch": _render_fetch, "make_db": _make_db, "make_http": _make_http,
            "mfa_prompt": lambda: getpass.getpass("Operator MFA code: "), **(deps or {})}
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--api-origin", required=True)
    p.add_argument("--db-name", required=True)
    p.add_argument("--confirm-db-name", required=True)
    p.add_argument("--render-service-id", required=True, help="the Gate D staging Render service id")
    p.add_argument("--operator-email", required=True, help="existing controlled staging SA/PA/SUP login")
    p.add_argument("--evidence-out", required=True, type=Path)
    p.add_argument("--check-binding", action="store_true", help="dry run: also read the Render binding (read-only)")
    p.add_argument("--apply", action="store_true", help="seed, capture and clean up (default: dry run)")
    args = p.parse_args(argv)
    now = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: E731
    run = uuid.uuid4().hex[:8]
    manifest: Dict[str, Any] = {"run": run, "mode": "apply" if args.apply else "dry-run",
                                "api_origin": args.api_origin, "db_name": args.db_name, "created_at": now()}
    try:
        validate_static(args.api_origin, args.db_name, args.confirm_db_name, args.evidence_out)
    except Refused as exc:
        print(f"refused before any connection: {exc}")
        return 2
    binding: Optional[Dict[str, Any]] = None
    uri: Optional[str] = None
    if args.apply or args.check_binding:
        api_key = os.environ.get("RENDER_API_KEY")
        try:
            if not api_key:
                raise Refused("RENDER_API_KEY not set (needed to read the staging service's configuration)")
            service, env_vars = deps["render_fetch"](args.render_service_id, api_key)
            uri, binding = resolve_binding(args.api_origin, args.db_name, service, env_vars,
                                           os.environ.get("MONGO_URL"))
        except Exception as exc:  # noqa: BLE001 - Refused, or a Render transport failure
            message = str(exc) if isinstance(exc, Refused) else "Render configuration could not be read"
            if api_key:
                message = message.replace(api_key, "[redacted]")
            manifest.update({"outcome": "refused_binding",
                             "errors": {"primary": {"type": type(exc).__name__, "message": message[:300]}}})
            _write(args.evidence_out, manifest)
            print(f"refused before any write: {message}; manifest written to {args.evidence_out}")
            return 2
        manifest["binding"] = binding
    fx = build_fixtures(run, now(), hasher=(None if args.apply else (lambda pw: "[not hashed in dry run]")))
    plan = {"run": run, "search_term": fx["search_term"], "binding": binding or "not checked (use --check-binding)",
            "rows": {c: [{k: v for k, v in r.items() if k not in SECRET_KEYS} for r in rows]
                     for c, rows in fx["rows"].items()},
            "sentinel_fields_on_targets": sorted(SECRET_KEYS), "markers": {**MARKERS, "apg_run_id": run},
            "operator": "existing login (email given)", "sessions": "only this run's sessions are revoked"}
    if not args.apply:
        print(json.dumps(plan, indent=1, default=str))
        print("dry run: nothing written.")
        return 0
    if "APG_OPERATOR_PASSWORD" not in os.environ:
        manifest.update({"outcome": "refused",
                         "errors": {"primary": {"type": "Refused", "message": "APG_OPERATOR_PASSWORD not set"}}})
        _write(args.evidence_out, manifest)
        return 2

    async def go() -> Dict[str, Any]:
        client = http = None
        try:
            client, db = deps["make_db"](uri, args.db_name)
            http = deps["make_http"](args.api_origin)
            return await orchestrate(db, http, fx, operator_email=args.operator_email,
                                     operator_password=os.environ["APG_OPERATOR_PASSWORD"],
                                     mfa_prompt=deps["mfa_prompt"], now=now)
        finally:
            for closer in (getattr(http, "aclose", None), getattr(client, "close", None)):
                try:
                    if closer:
                        res = closer()
                        if asyncio.iscoroutine(res):
                            await res
                except Exception:  # noqa: BLE001
                    pass

    try:
        manifest.update(asyncio.run(go()))
    except BaseException as exc:  # noqa: BLE001 - failures before orchestration, or an interrupt there
        interrupted = isinstance(exc, (KeyboardInterrupt, SystemExit))
        manifest.update({"outcome": "interrupted" if interrupted else "failed",
                         "errors": {"primary": _err(exc), "cleanup": [], "session_revocation": []},
                         "trace_tail": traceback.format_exc().splitlines()[-3:]})
    _write(args.evidence_out, manifest)
    ok = run_passed(manifest)
    print(f"outcome={manifest.get('outcome')} passed={ok}; manifest written to {args.evidence_out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
