"""FF-44-R004 Run 2: backend/scripts/restore_invariants.py reads only planted
synthetic fixtures, checks their stored expectations, and refuses anything
that would read a real row or a non-local target."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "restore_invariants.py"
_spec = importlib.util.spec_from_file_location("restore_invariants", SCRIPT)
ri = importlib.util.module_from_spec(_spec)
sys.modules["restore_invariants"] = ri
_spec.loader.exec_module(ri)


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def limit(self, n):
        return self.rows[:n]

    def __iter__(self):
        return iter(self.rows)


def _match(row, query):
    return all(row.get(k) == v for k, v in query.items())


class _Coll:
    def __init__(self, rows):
        self.rows = rows
        self.projections = []

    def find(self, query, projection=None):
        self.projections.append(projection)
        keep = [k for k, on in (projection or {}).items() if on]
        out = []
        for row in self.rows:
            if _match(row, query):
                out.append({k: row[k] for k in keep if k in row} if keep else dict(row))
        return _Cursor(out)

    def count_documents(self, query):
        return sum(1 for r in self.rows if _match(r, query))

    def insert_one(self, doc):  # pragma: no cover - the script must never call it
        raise AssertionError("restore_invariants wrote to the database")


class _DB(dict):
    def __missing__(self, name):
        self[name] = _Coll([])
        return self[name]


SPEC = {"fixtures": [
    {"id": "F2", "title": "Expired grant",
     "checks": [{"collection": "leasee_grants", "match": {"id": "rr-grant-1"},
                 "expect": {"effective_until": {"unchanged": True}, "status": {"equals": "active"}}}],
     "app_check": "Access is denied at the current clock"},
    {"id": "F1", "title": "Queued invoice email",
     "checks": [{"collection": "notice_dispatches", "match": {"id": "rr-dispatch-1"},
                 "expect": {"state": {"in": ["pending", "held"]}, "sent_at": {"exists": False}}},
                {"collection": "email_outbox", "count": {"ref_id": "rr-invoice-1"}, "expect_count": 0}]},
    {"id": "F6", "title": "Job switch control", "app_check": "The background jobs line shows every job off"},
]}


def _db():
    db = _DB()
    db["leasee_grants"] = _Coll([{"id": "rr-grant-1", "effective_until": "2026-01-01T00:00:00+00:00",
                                  "status": "active", "secret_note": "never read"},
                                 {"id": "real-grant", "effective_until": "2030-01-01", "status": "active"}])
    db["notice_dispatches"] = _Coll([{"id": "rr-dispatch-1", "state": "pending"}])
    db["email_outbox"] = _Coll([{"ref_id": "real-invoice"}])
    return db


def _both(db_before, db_after, spec=SPEC):
    fixtures = ri.validate_spec(spec)
    before = ri.run(db_before, fixtures, stage="before")
    return ri.run(db_after, fixtures, stage="after", before=ri.before_index(before))


def test_an_intact_restore_passes_and_app_checks_are_never_counted_as_passes():
    after = _both(_db(), _db())
    assert after["passed"] is True
    results = {f["id"]: f["result"] for f in after["fixtures"]}
    assert results == {"F2": "pass", "F1": "pass", "F6": "not checked here"}
    assert after["fixtures"][0]["app_check"]["result"] == "not checked here"


def test_a_changed_field_a_sent_notice_and_an_outbox_row_each_fail():
    restored = _db()
    restored["leasee_grants"].rows[0]["effective_until"] = "2027-01-01T00:00:00+00:00"
    restored["notice_dispatches"].rows[0].update({"state": "sent", "sent_at": "now"})
    restored["email_outbox"].rows.append({"ref_id": "rr-invoice-1"})
    after = _both(_db(), restored)
    assert after["passed"] is False
    problems = [p for f in after["fixtures"] for c in f["checks"] for p in c.get("problems", [])]
    assert any("effective_until changed" in p for p in problems)
    assert any("state is 'sent'" in p for p in problems)
    assert any("sent_at is present" in p for p in problems)
    assert any("count 1, expected 0" in p for p in problems)


def test_a_missing_fixture_row_fails_rather_than_passing_silently():
    restored = _db()
    restored["notice_dispatches"].rows.clear()
    after = _both(_db(), restored)
    f1 = next(f for f in after["fixtures"] if f["id"] == "F1")
    assert f1["result"] == "fail" and "0 matching rows" in f1["checks"][0]["problems"][0]


def test_only_the_asserted_fields_of_synthetic_rows_are_read():
    db = _db()
    report = ri.run(db, ri.validate_spec(SPEC), stage="before")
    assert db["leasee_grants"].projections == [{"effective_until": 1, "status": 1, "_id": 0}]
    assert "never read" not in json.dumps(report) and "2030-01-01" not in json.dumps(report)


@pytest.mark.parametrize("query", [
    {"status": "active"},                       # no id at all: would read real rows
    {"id": "grant-1"},                          # an id, but not a synthetic one
    {"id": {"$regex": "^rr-"}},                 # an operator could widen the match
    {"$or": [{"id": "rr-1"}, {"status": "active"}]},
    {"id": "rr-1", "status": {"$ne": "x"}},
    {},
])
def test_a_query_that_could_read_a_real_row_is_refused(query):
    spec = {"fixtures": [{"id": "F9", "checks": [
        {"collection": "c", "match": query, "expect": {"status": {"exists": True}}}]}]}
    with pytest.raises(ri.SpecError):
        ri.validate_spec(spec)
    count_spec = {"fixtures": [{"id": "F9", "checks": [{"collection": "c", "count": query, "expect_count": 0}]}]}
    with pytest.raises(ri.SpecError):
        ri.validate_spec(count_spec)


@pytest.mark.parametrize("bad", [
    {},
    {"fixtures": []},
    {"fixtures": [{"id": "F1"}]},                                                    # nothing to check
    {"fixtures": [{"id": "F1", "app_check": "x"}, {"id": "F1", "app_check": "y"}]},  # duplicate id
    {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "match": {"id": "rr-1"}, "expect": {}}]}]},
    {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "match": {"id": "rr-1"},
                                          "expect": {"f": {"greater": 1}}}]}]},
    {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "count": {"id": "rr-1"}}]}]},
    {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "match": {"id": "rr-1"}, "count": {"id": "rr-1"},
                                          "expect": {"f": {"exists": True}}, "expect_count": 0}]}]},
])
def test_a_malformed_spec_is_refused(bad):
    with pytest.raises(ri.SpecError):
        ri.validate_spec(bad)


@pytest.mark.parametrize("uri", [
    "mongodb://user:pw@127.0.0.1:27017",
    "mongodb+srv://cluster0.example.mongodb.net",
    "mongodb://127.0.0.1:27017,db.example.com:27017",
    "http://127.0.0.1:27017",
])
def test_a_non_local_target_or_a_uri_with_credentials_is_refused(uri):
    with pytest.raises(SystemExit):
        ri.check_target(uri, None)


def test_a_named_host_and_local_hosts_are_accepted():
    ri.check_target("mongodb://127.0.0.1:27017", None)
    ri.check_target("mongodb://localhost:27018", None)
    ri.check_target("mongodb+srv://rr-run2.example.mongodb.net", "rr-run2.example.mongodb.net")


class _Admin:
    def __init__(self, roles):
        self.roles = roles

    def command(self, name):
        assert name == "connectionStatus"
        return {"authInfo": {"authenticatedUserRoles": [{"role": r, "db": "admin"} for r in self.roles]}}


@pytest.mark.parametrize("roles,ok", [([], True), (["read"], True), (["readAnyDatabase"], True),
                                      (["readWrite"], False), (["read", "dbAdmin"], False)])
def test_only_read_roles_may_run_it(roles, ok):
    client = type("C", (), {"admin": _Admin(roles)})()
    if ok:
        ri.check_read_only(client)
    else:
        with pytest.raises(SystemExit):
            ri.check_read_only(client)


def test_main_runs_both_stages_end_to_end(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    dbs = {"source": _db(), "restored": _db()}
    dbs["restored"]["notice_dispatches"].rows[0]["state"] = "sent"

    class _Client:
        def __init__(self, uri, **kwargs):
            assert "password" not in kwargs
            self.admin = _Admin([])
            self.port = uri.rsplit(":", 1)[1]

        def __getitem__(self, name):
            return dbs["source" if self.port == "27017" else "restored"]

    import pymongo
    monkeypatch.setattr(pymongo, "MongoClient", _Client)
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(spec),
                    "--stage", "before", "--out", str(before)]) == 0
    code = ri.main(["--uri", "mongodb://127.0.0.1:27018", "--db", "rr", "--spec", str(spec),
                    "--stage", "after", "--before", str(before), "--out", str(after)])
    assert code == 1
    report = json.loads(after.read_text())
    assert report["passed"] is False and len(report["spec_sha256"]) == 64
    out = capsys.readouterr().out
    assert "F1: fail" in out and "F2: pass" in out and "F6: not checked here" in out


def test_main_refuses_an_after_stage_without_its_before_record(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(spec),
                    "--stage", "after", "--out", str(tmp_path / "a.json")]) == 2
