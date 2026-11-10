#!/usr/bin/env python3
"""FF-44-R004 restore rehearsal Run 2: read-only invariant checks of planted fixtures.

Run 2 plants synthetic fixtures (ids starting ``rr-``) in a staging-derived
copy, restores it into an isolated target and boots the application with every
job off. This script checks, in the restored database, the stored half of each
fixture's expected result. Behaviour only the running application can show
(an expired grant denied at the current clock, the ``background jobs:`` line,
a recovery read failing closed) is declared in the spec as ``app_check`` and
reported "not checked here", never as a pass.

The fixtures, their collections and fields come from a JSON spec bound with
each domain owner before the run (docs/STAGING_REHEARSAL_RUNBOOK.md §4E and the
Run 2 plan). It is data, not code, so a binding changes without a release.

Read-only and confined to synthetic rows:
- every query must match a string starting ``rr-`` on an id-like field, so no
  real row is ever read; the spec is refused otherwise;
- it reads only the fields a check names (a projection), and writes nothing;
- it connects to 127.0.0.1 / localhost only, unless ``--allow-host`` names the
  one other host; credentials never ride in the URI: a ``--user`` takes its
  password from RESTORE_READ_PASSWORD (``op run``) or a hidden prompt, and the
  signed-in user must hold read roles only, or it stops;
- it prints no secret and only the asserted fields of synthetic rows.

Two stages. ``before`` (on the source copy, after planting) records the asserted
fields; ``after`` (on the restored copy) checks every expectation and compares
fields marked ``unchanged`` with the before record.

    python backend/scripts/restore_invariants.py --uri mongodb://127.0.0.1:27017 --db rr_copy \\
        --spec run2-spec.json --stage before --out before.json
    python backend/scripts/restore_invariants.py --uri mongodb://127.0.0.1:27018 --db rr_copy \\
        --spec run2-spec.json --stage after --before before.json --out after.json

Exit status: 0 when every check passes, 1 when any fails, 2 on a refused spec,
target or user. A spec check looks like::

    {"fixtures": [
      {"id": "F2", "title": "Expired grant",
       "checks": [
         {"collection": "leasee_grants", "match": {"id": "rr-grant-1"},
          "expect": {"effective_until": {"unchanged": true}, "status": {"equals": "active"}}},
         {"collection": "notification_dispatches", "count": {"ref_id": "rr-invoice-1", "channel": "email"},
          "expect_count": 0}],
       "app_check": "Access is denied at the current clock"}]}

Field expectations: ``equals``, ``in`` (a list), ``exists`` (true/false),
``unchanged`` (equal to the before stage). Dotted paths reach nested fields.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

SYNTHETIC_PREFIX = "rr-"
ID_FIELDS = ("id", "_id", "ref_id", "purchase_id", "invoice_id", "record_id", "grant_id", "document_id",
             "client_write_id", "subject_id", "resource_id")
READ_ROLES = {"read", "readAnyDatabase"}
FIELD_OPS = {"equals", "in", "exists", "unchanged"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_MISSING = object()


class SpecError(ValueError):
    """The spec would read outside the synthetic fixtures, or is malformed."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# The spec
# ---------------------------------------------------------------------------

def _synthetic_match(match: Any) -> bool:
    """True when the query pins at least one id-like field to an ``rr-`` string."""
    if not isinstance(match, dict) or not match:
        return False
    for key, value in match.items():
        if key.startswith("$"):
            return False  # no operators at the top level: equality on fields only
        if isinstance(value, dict):
            return False  # no operators on a field either
    return any(isinstance(match.get(f), str) and match[f].startswith(SYNTHETIC_PREFIX) for f in ID_FIELDS)


def validate_spec(spec: Any) -> List[Dict[str, Any]]:
    if not isinstance(spec, dict) or not isinstance(spec.get("fixtures"), list) or not spec["fixtures"]:
        raise SpecError("the spec needs a non-empty 'fixtures' list")
    seen = set()
    for fixture in spec["fixtures"]:
        fid = fixture.get("id") if isinstance(fixture, dict) else None
        if not isinstance(fid, str) or not fid or fid in seen:
            raise SpecError("every fixture needs a unique string 'id'")
        seen.add(fid)
        checks = fixture.get("checks", [])
        if not isinstance(checks, list) or (not checks and not fixture.get("app_check")):
            raise SpecError(f"{fid}: needs 'checks' or an 'app_check'")
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("collection"), str) or not check["collection"]:
                raise SpecError(f"{fid}: every check names a collection")
            has_match, has_count = "match" in check, "count" in check
            if has_match == has_count:
                raise SpecError(f"{fid}: a check has exactly one of 'match' or 'count'")
            query = check["match"] if has_match else check["count"]
            if not _synthetic_match(query):
                raise SpecError(f"{fid}: {check['collection']}: the query must pin an id field to an "
                                f"'{SYNTHETIC_PREFIX}' value, with plain equality only")
            if has_match:
                expect = check.get("expect")
                if not isinstance(expect, dict) or not expect:
                    raise SpecError(f"{fid}: a 'match' check needs a non-empty 'expect'")
                for field, rule in expect.items():
                    if not isinstance(rule, dict) or len(rule) != 1 or set(rule) - FIELD_OPS:
                        raise SpecError(f"{fid}: {field}: one of {sorted(FIELD_OPS)}")
                    if "in" in rule and not isinstance(rule["in"], list):
                        raise SpecError(f"{fid}: {field}: 'in' takes a list")
            elif not isinstance(check.get("expect_count"), int) or check["expect_count"] < 0:
                raise SpecError(f"{fid}: a 'count' check needs a non-negative integer 'expect_count'")
    return spec["fixtures"]


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def _get(doc: Optional[Dict[str, Any]], path: str) -> Any:
    node: Any = doc
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _plain(value: Any) -> Any:
    """JSON-safe form for the report (dates, ObjectIds and the like as text)."""
    if value is _MISSING:
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return str(value)


def _check_key(fixture_id: str, index: int) -> str:
    return f"{fixture_id}#{index}"


def read_check(db, check: Dict[str, Any]) -> Dict[str, Any]:
    """The observed state for one check: asserted fields only, or a count."""
    coll = db[check["collection"]]
    if "count" in check:
        return {"count": coll.count_documents(check["count"])}
    fields = list(check["expect"])
    projection = {field: 1 for field in fields}
    projection["_id"] = 0
    rows = list(coll.find(check["match"], projection).limit(2))
    observed: Dict[str, Any] = {"rows": len(rows)}
    if len(rows) == 1:
        observed["fields"] = {f: _plain(_get(rows[0], f)) for f in fields}
        observed["present"] = {f: _get(rows[0], f) is not _MISSING for f in fields}
    return observed


def evaluate(check: Dict[str, Any], observed: Dict[str, Any],
             before: Optional[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    problems: List[str] = []
    if "count" in check:
        if observed["count"] != check["expect_count"]:
            problems.append(f"count {observed['count']}, expected {check['expect_count']}")
        return not problems, problems
    if observed["rows"] != 1:
        return False, [f"{observed['rows']} matching rows, expected exactly 1"]
    for field, rule in check["expect"].items():
        value, present = observed["fields"][field], observed["present"][field]
        op, want = next(iter(rule.items()))
        if op == "equals" and (not present or value != want):
            problems.append(f"{field} is {value!r}, expected {want!r}")
        elif op == "in" and (not present or value not in want):
            problems.append(f"{field} is {value!r}, expected one of {want!r}")
        elif op == "exists" and present != bool(want):
            problems.append(f"{field} {'is missing' if want else 'is present'}")
        elif op == "unchanged":
            if before is None or "fields" not in before:
                problems.append(f"{field}: no before record to compare with")
            elif before["fields"].get(field) != value or before["present"].get(field) != present:
                problems.append(f"{field} changed: {before['fields'].get(field)!r} -> {value!r}")
    return not problems, problems


def run(db, fixtures: List[Dict[str, Any]], *, stage: str,
        before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read every check. In the after stage, judge it. Returns the report."""
    report: Dict[str, Any] = {"stage": stage, "at": now(), "fixtures": [], "passed": None}
    all_ok = True
    for fixture in fixtures:
        entry: Dict[str, Any] = {"id": fixture["id"], "title": fixture.get("title"), "checks": []}
        for index, check in enumerate(fixture.get("checks", [])):
            observed = read_check(db, check)
            item = {"key": _check_key(fixture["id"], index), "collection": check["collection"], "observed": observed}
            if stage == "after":
                prior = (before or {}).get(item["key"])
                ok, problems = evaluate(check, observed, prior)
                item.update({"result": "pass" if ok else "fail", "problems": problems})
                all_ok = all_ok and ok
            entry["checks"].append(item)
        if fixture.get("app_check"):
            entry["app_check"] = {"text": fixture["app_check"], "result": "not checked here"}
        if stage == "after":
            results = [c["result"] for c in entry["checks"]]
            entry["result"] = ("fail" if "fail" in results else "pass" if results else "not checked here")
        report["fixtures"].append(entry)
    if stage == "after":
        report["passed"] = all_ok
    return report


def before_index(report: Dict[str, Any]) -> Dict[str, Any]:
    return {c["key"]: c["observed"] for f in report.get("fixtures", []) for c in f.get("checks", [])}


# ---------------------------------------------------------------------------
# Target and user
# ---------------------------------------------------------------------------

def check_target(uri: str, allow_host: Optional[str]) -> None:
    parts = urlsplit(uri)
    if parts.scheme not in ("mongodb", "mongodb+srv"):
        raise SystemExit("STOP: the URI must be mongodb:// or mongodb+srv://")
    if "@" in parts.netloc:
        raise SystemExit("STOP: the URI must not carry a user or password (use --user)")
    hosts = [h.rsplit(":", 1)[0] if not h.startswith("[") else h.split("]")[0].lstrip("[")
             for h in parts.netloc.split(",") if h]
    for host in hosts:
        if host not in LOCAL_HOSTS and host != allow_host:
            raise SystemExit(f"STOP: {host} is not local; name it with --allow-host to read it")


def check_read_only(client) -> None:
    status = client.admin.command("connectionStatus")
    roles = {r.get("role") for r in status.get("authInfo", {}).get("authenticatedUserRoles", [])}
    if roles - READ_ROLES:
        raise SystemExit(f"STOP: the signed-in user holds {sorted(roles - READ_ROLES)}; read roles only")


def _password() -> str:
    value = os.environ.get("RESTORE_READ_PASSWORD", "")
    if value:
        return value
    if not sys.stdin.isatty():
        raise SystemExit("STOP: no RESTORE_READ_PASSWORD and no terminal to ask on")
    return getpass.getpass("read-only password (hidden): ")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--uri", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--stage", required=True, choices=("before", "after"))
    parser.add_argument("--before", type=Path, help="the before stage's report (after stage)")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--allow-host", help="the one non-local host this run may read")
    parser.add_argument("--user", help="a read-only user; the password comes from RESTORE_READ_PASSWORD")
    args = parser.parse_args(argv)

    try:
        fixtures = validate_spec(json.loads(args.spec.read_text(encoding="utf-8")))
    except (SpecError, json.JSONDecodeError) as exc:
        print(f"STOP: spec refused: {exc}", file=sys.stderr)
        return 2
    if args.stage == "after" and not args.before:
        print("STOP: the after stage needs --before", file=sys.stderr)
        return 2
    try:
        check_target(args.uri, args.allow_host)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2

    from pymongo import MongoClient
    auth = {"username": args.user, "password": _password()} if args.user else {}
    client = MongoClient(args.uri, serverSelectionTimeoutMS=15000, **auth)
    try:
        check_read_only(client)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2
    before = before_index(json.loads(args.before.read_text(encoding="utf-8"))) if args.before else None
    report = run(client[args.db], fixtures, stage=args.stage, before=before)
    report.update({"db": args.db, "spec_sha256": hashlib.sha256(args.spec.read_bytes()).hexdigest()})
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    for fixture in report["fixtures"]:
        line = f"{fixture['id']}: {fixture.get('result', 'recorded')}"
        if fixture.get("app_check"):
            line += f" (app check, not checked here: {fixture['app_check']['text']})"
        print(line)
        for check in fixture["checks"]:
            for problem in check.get("problems", []):
                print(f"  {check['key']} {check['collection']}: {problem}")
    if args.stage == "before":
        return 0
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
