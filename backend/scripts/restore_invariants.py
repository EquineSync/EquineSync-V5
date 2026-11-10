#!/usr/bin/env python3
"""FF-44-R004 restore rehearsal Run 2: read-only invariant checks of planted fixtures.

Run 2 plants synthetic fixtures (ids starting ``rr-``) in a staging-derived
copy, restores it into an isolated target and boots the application with every
job off. This script checks, in the restored database, the stored half of each
fixture's expected result. Behaviour only the running application can show
(an expired grant denied at the current clock, the ``background jobs:`` line,
a recovery read failing closed) is declared in the spec as ``app_check`` and
reported "not checked here". A fixture with an app half never reads "pass":
at best "stored pass; app not checked".

The fixtures, their collections and fields come from a JSON spec bound with
each domain owner before the run (docs/STAGING_REHEARSAL_RUNBOOK.md §4E and the
Run 2 plan). It is data, not code, so a binding changes without a release.

Read-only and confined to synthetic rows:
- every query must pin an id-like field to an ``rr-`` string with plain
  equality (no operators), so no real row is ever read; the spec is refused
  otherwise;
- it reads only the fields a check names (an inclusion projection; ``_id``,
  ``$`` paths and overlapping paths are refused) and writes nothing;
- the target is parsed as pymongo parses it: every host must be local unless
  ``--allow-host`` names it, and the URI may carry no user or password. A
  single local host is reached directly, never by replica-set discovery. A
  ``--user`` takes its password from RESTORE_READ_PASSWORD (``op run``) or a
  hidden prompt, and must hold read roles only;
- it prints no secret and only the asserted fields of synthetic rows.

Two stages. ``before`` (on the source copy, after planting) records each
asserted field with its type; ``after`` (on the restored copy) checks every
expectation, compares ``unchanged`` fields by value and type, and refuses a
before record made from a different spec. A check on a collection the target
does not have fails rather than passing on zero rows.

    python backend/scripts/restore_invariants.py --uri mongodb://127.0.0.1:27017 --db rr_copy \\
        --spec run2-spec.json --stage before --out before.json
    python backend/scripts/restore_invariants.py --uri mongodb://127.0.0.1:27018 --db rr_copy \\
        --spec run2-spec.json --stage after --before before.json --out after.json

Exit status: 0 when every stored check passes (app checks are listed as still
to do), 1 when any fails, 2 on a refused spec, target, user or before record,
or on any error reading the target. A spec check looks like::

    {"fixtures": [
      {"id": "F2", "title": "Expired grant",
       "checks": [
         {"collection": "leasee_grants", "match": {"id": "rr-grant-1"},
          "expect": {"effective_until": {"unchanged": true}, "status": {"equals": "active"}}},
         {"collection": "invoice_notice_attempts", "count": {"_id": "rr-notice-2"}, "expect_count": 0}],
       "app_check": "Access is denied at the current clock"}]}

Field expectations: ``equals``, ``in`` (a list), ``exists`` (true/false),
``unchanged``. Values are compared as MongoDB extended JSON:
- ``unchanged`` compares canonical extended JSON, so a change of BSON type at
  any depth fails (a date inside a sub-document restored as a string, an int
  as a double);
- ``equals`` and ``in`` compare relaxed extended JSON, so a 64-bit 5 equals the
  spec's 5 but ``true`` never matches 1 and 5 never matches 5.0; a date is
  written ``{"$date": "2026-01-01T00:00:00Z"}``.
Dotted paths reach into sub-documents. A path that meets an array fails the
check ("crosses an array"): name the whole field and use ``unchanged``.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from bson import json_util
from bson.json_util import CANONICAL_JSON_OPTIONS, RELAXED_JSON_OPTIONS

SYNTHETIC_PREFIX = "rr-"
ID_FIELDS = ("id", "_id", "ref_id", "purchase_id", "invoice_id", "record_id", "grant_id", "document_id",
             "client_write_id", "subject_id", "resource_id")
READ_ROLES = {"read", "readAnyDatabase"}
FIELD_OPS = {"equals", "in", "exists", "unchanged"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_SRV_URI = re.compile(r"^mongodb\+srv://([A-Za-z0-9.-]+)(/[A-Za-z0-9_.-]*)?(\?[A-Za-z0-9_=&.-]*)?$")
_MISSING = object()
_ARRAY = object()  # a dotted path met an array part-way


class SpecError(ValueError):
    """The spec would read outside the synthetic fixtures, or is malformed."""


class Refused(Exception):
    """A target, user or before record this run will not use (exit 2)."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# The spec
# ---------------------------------------------------------------------------

def _synthetic_match(match: Any) -> bool:
    """True when the query pins at least one id-like field to an ``rr-`` string, equality only."""
    if not isinstance(match, dict) or not match:
        return False
    for key, value in match.items():
        if not isinstance(key, str) or key.startswith("$") or isinstance(value, (dict, list)):
            return False
    return any(isinstance(match.get(f), str) and match[f].startswith(SYNTHETIC_PREFIX) for f in ID_FIELDS)


def _check_paths(fid: str, fields: List[str]) -> None:
    for field in fields:
        parts = field.split(".")
        if not field or any(not p or p.startswith("$") for p in parts) or parts[0] == "_id":
            raise SpecError(f"{fid}: {field!r}: expect a named field (not _id, not a $ path)")
    for a in fields:
        for b in fields:
            if a != b and b.startswith(a + "."):
                raise SpecError(f"{fid}: {a!r} and {b!r} overlap; expect one or the other")


def validate_spec(spec: Any) -> List[Dict[str, Any]]:
    if not isinstance(spec, dict) or not isinstance(spec.get("fixtures"), list) or not spec["fixtures"]:
        raise SpecError("the spec needs a non-empty 'fixtures' list")
    seen = set()
    stored = 0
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
                _check_paths(fid, list(expect))
                for field, rule in expect.items():
                    if not isinstance(rule, dict) or len(rule) != 1 or set(rule) - FIELD_OPS:
                        raise SpecError(f"{fid}: {field}: one of {sorted(FIELD_OPS)}")
                    if "in" in rule and not isinstance(rule["in"], list):
                        raise SpecError(f"{fid}: {field}: 'in' takes a list")
                    for value in ([rule["equals"]] if "equals" in rule else rule.get("in", [])):
                        try:
                            _spec_value(value)  # a typed value like {"$date": ...} must parse now, not after the restore
                        except Exception as exc:
                            raise SpecError(f"{fid}: {field}: {value!r} is not valid extended JSON ({exc})") from exc
            elif type(check.get("expect_count")) is not int or check["expect_count"] < 0:
                raise SpecError(f"{fid}: a 'count' check needs a non-negative integer 'expect_count'")
            stored += 1
    if not stored:
        raise SpecError("the spec has no stored checks: a run of app checks alone verifies nothing here")
    return spec["fixtures"]


def spec_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def _get(doc: Optional[Dict[str, Any]], path: str) -> Any:
    node: Any = doc
    for part in path.split("."):
        if isinstance(node, list):
            return _ARRAY
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _canonical(value: Any) -> str:
    """Every BSON type at every depth, in stored field order: the key ``unchanged`` compares."""
    return json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS)


def _relaxed(value: Any) -> str:
    """Numbers by kind (int vs double, not 32 vs 64 bit), dates as $date: the key ``equals`` compares."""
    return json_util.dumps(value, json_options=RELAXED_JSON_OPTIONS, sort_keys=True)


def _spec_value(want: Any) -> str:
    """A spec value read as extended JSON, so {"$date": ...} means a date."""
    return _relaxed(json_util.loads(json.dumps(want)))


def _check_key(fixture_id: str, index: int) -> str:
    return f"{fixture_id}#{index}"


def read_check(db, check: Dict[str, Any], existing: Optional[Set[str]] = None) -> Dict[str, Any]:
    """The observed state for one check: asserted fields (with their types) only, or a count."""
    if existing is not None and check["collection"] not in existing:
        return {"collection_missing": True}
    coll = db[check["collection"]]
    if "count" in check:
        return {"count": coll.count_documents(check["count"])}
    fields = list(check["expect"])
    projection = {field: 1 for field in fields}
    projection["_id"] = 0  # _id is never an expectation (refused in the spec)
    rows = list(coll.find(check["match"], projection).limit(2))
    observed: Dict[str, Any] = {"rows": len(rows)}
    if len(rows) == 1:
        values = {f: _get(rows[0], f) for f in fields}
        observed["crosses_array"] = sorted(f for f, v in values.items() if v is _ARRAY)
        kept = {f: v for f, v in values.items() if v is not _ARRAY}
        observed["present"] = {f: v is not _MISSING for f, v in kept.items()}
        found = {f: v for f, v in kept.items() if v is not _MISSING}
        observed["fields"] = {f: json.loads(_relaxed(v)) for f, v in found.items()}  # readable, synthetic rows only
        observed["canonical"] = {f: _canonical(v) for f, v in found.items()}
        observed["relaxed"] = {f: _relaxed(v) for f, v in found.items()}
    return observed


def evaluate(check: Dict[str, Any], observed: Dict[str, Any],
             before: Optional[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    if observed.get("collection_missing"):
        return False, [f"the target has no collection {check['collection']!r}"]
    problems: List[str] = []
    if "count" in check:
        if observed["count"] != check["expect_count"]:
            problems.append(f"count {observed['count']}, expected {check['expect_count']}")
        return not problems, problems
    if observed["rows"] != 1:
        return False, [f"{observed['rows']} matching rows, expected exactly 1"]
    for field, rule in check["expect"].items():
        if field in observed["crosses_array"]:
            problems.append(f"{field}: the path crosses an array; name the whole field and use 'unchanged'")
            continue
        present = observed["present"][field]
        relaxed, canonical = observed["relaxed"].get(field), observed["canonical"].get(field)
        op, want = next(iter(rule.items()))
        if op == "equals" and (not present or relaxed != _spec_value(want)):
            problems.append(f"{field} is {relaxed if present else 'missing'}, expected {_spec_value(want)}")
        elif op == "in" and (not present or relaxed not in {_spec_value(w) for w in want}):
            problems.append(f"{field} is {relaxed if present else 'missing'}, expected one of "
                            f"{[_spec_value(w) for w in want]}")
        elif op == "exists" and present != bool(want):
            problems.append(f"{field} {'is missing' if want else 'is present'}")
        elif op == "unchanged":
            if before is None or "present" not in before or field not in before.get("present", {}):
                problems.append(f"{field}: no before record to compare with")
            else:
                was_present, was = before["present"][field], before.get("canonical", {}).get(field)
                if was_present != present or was != canonical:
                    problems.append(f"{field} changed: {was if was_present else 'missing'} -> "
                                    f"{canonical if present else 'missing'}")
    return not problems, problems


def run(db, fixtures: List[Dict[str, Any]], *, stage: str,
        before: Optional[Dict[str, Any]] = None, existing: Optional[Set[str]] = None) -> Dict[str, Any]:
    """Read every check. In the after stage, judge it. Returns the report."""
    report: Dict[str, Any] = {"stage": stage, "at": now(), "fixtures": [], "passed": None,
                              "stored_checks": 0, "app_checks_pending": 0}
    stored_ok = True
    for fixture in fixtures:
        entry: Dict[str, Any] = {"id": fixture["id"], "title": fixture.get("title"), "checks": []}
        for index, check in enumerate(fixture.get("checks", [])):
            observed = read_check(db, check, existing if stage == "after" else None)
            item = {"key": _check_key(fixture["id"], index), "collection": check["collection"], "observed": observed}
            report["stored_checks"] += 1
            if stage == "after":
                prior = (before or {}).get(item["key"])
                ok, problems = evaluate(check, observed, prior)
                item.update({"result": "pass" if ok else "fail", "problems": problems})
                stored_ok = stored_ok and ok
            entry["checks"].append(item)
        if fixture.get("app_check"):
            entry["app_check"] = {"text": fixture["app_check"], "result": "not checked here"}
            report["app_checks_pending"] += 1
        if stage == "after":
            results = [c["result"] for c in entry["checks"]]
            if "fail" in results:
                entry["result"] = "fail"
            elif results and fixture.get("app_check"):
                entry["result"] = "stored pass; app not checked"
            elif results:
                entry["result"] = "pass"
            else:
                entry["result"] = "not checked here"
        report["fixtures"].append(entry)
    if stage == "after":
        # Stored checks only: app checks are listed in app_checks_pending, never counted as passed.
        report["passed"] = stored_ok and report["stored_checks"] > 0
    return report


def before_index(report: Dict[str, Any]) -> Dict[str, Any]:
    return {c["key"]: c["observed"] for f in report.get("fixtures", []) for c in f.get("checks", [])}


def check_before_record(before: Any, digest: str) -> None:
    if not isinstance(before, dict) or before.get("stage") != "before":
        raise Refused("the --before file is not a before-stage report")
    if before.get("spec_sha256") != digest:
        raise Refused("the --before report was made from a different spec; rerun the before stage")


# ---------------------------------------------------------------------------
# Target and user
# ---------------------------------------------------------------------------

def check_target(uri: str, allow_host: Optional[str]) -> Dict[str, Any]:
    """Validate the target as pymongo will read it. Returns extra MongoClient options."""
    if uri.startswith("mongodb+srv://"):
        # pymongo would resolve the SRV record to check it; accept only the exact named host.
        found = _SRV_URI.match(uri)
        if not found:
            raise Refused("the mongodb+srv URI has characters this run does not accept (no user or password)")
        if found.group(1) != allow_host:
            raise Refused(f"{found.group(1)} is not local; name it with --allow-host to read it")
        return {}
    if not uri.startswith("mongodb://"):
        raise Refused("the URI must be mongodb:// or mongodb+srv://")
    from pymongo import uri_parser
    try:
        parsed = uri_parser.parse_uri(uri)
    except Exception as exc:  # pymongo's InvalidURI, ConfigurationError, ValueError
        raise Refused(f"the URI does not parse: {exc}") from exc
    if parsed.get("username") is not None or parsed.get("password") is not None:
        raise Refused("the URI must not carry a user or password (use --user)")
    hosts = [host for host, _port in parsed["nodelist"]]
    for host in hosts:
        if host not in LOCAL_HOSTS and host != allow_host:
            raise Refused(f"{host} is not local; name it with --allow-host to read it")
    if len(hosts) == 1 and hosts[0] in LOCAL_HOSTS:
        return {"directConnection": True}  # no replica-set discovery onward to other members
    return {}


def check_read_only(client) -> None:
    status = client.admin.command("connectionStatus")
    roles = {r.get("role") for r in status.get("authInfo", {}).get("authenticatedUserRoles", [])}
    if roles - READ_ROLES:
        raise Refused(f"the signed-in user holds {sorted(roles - READ_ROLES)}; read roles only")


def _password() -> str:
    value = os.environ.get("RESTORE_READ_PASSWORD", "")
    if value:
        return value
    if not sys.stdin.isatty():
        raise Refused("no RESTORE_READ_PASSWORD and no terminal to ask on")
    return getpass.getpass("read-only password (hidden): ")


def _stop(message: Any) -> int:
    print(f"STOP: {message}", file=sys.stderr)
    return 2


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
        raw = args.spec.read_bytes()
        fixtures = validate_spec(json.loads(raw.decode("utf-8")))
        digest = spec_digest(raw)
        before = None
        if args.stage == "after":
            if not args.before:
                raise Refused("the after stage needs --before")
            before_report = json.loads(args.before.read_text(encoding="utf-8"))
            check_before_record(before_report, digest)
            before = before_index(before_report)
        client_options = check_target(args.uri, args.allow_host)
    except (SpecError, Refused, OSError, ValueError) as exc:
        return _stop(exc)

    from pymongo import MongoClient
    from pymongo.errors import PyMongoError
    try:
        auth = {"username": args.user, "password": _password()} if args.user else {}
        client = MongoClient(args.uri, serverSelectionTimeoutMS=15000, **client_options, **auth)
        check_read_only(client)
        db = client[args.db]
        existing = set(db.list_collection_names()) if args.stage == "after" else None
        report = run(db, fixtures, stage=args.stage, before=before, existing=existing)
    except Refused as exc:
        return _stop(exc)
    except PyMongoError as exc:
        return _stop(f"could not read the target: {type(exc).__name__}")
    report.update({"db": args.db, "spec_sha256": digest})
    try:
        args.out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        return _stop(f"could not write {args.out}: {exc}")
    for fixture in report["fixtures"]:
        line = f"{fixture['id']}: {fixture.get('result', 'recorded')}"
        if fixture.get("app_check"):
            line += f" (app check, not checked here: {fixture['app_check']['text']})"
        print(line)
        for check in fixture["checks"]:
            for problem in check.get("problems", []):
                print(f"  {check['key']} {check['collection']}: {problem}")
    print(f"stored checks: {report['stored_checks']}; app checks still to do: {report['app_checks_pending']}")
    if args.stage == "before":
        return 0
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
