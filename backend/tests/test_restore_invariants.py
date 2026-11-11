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
        # As Mongo does for a dotted inclusion: the top-level field comes back (lists included).
        keep = {k.split(".")[0] for k, on in (projection or {}).items() if on}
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

    def list_collection_names(self):
        return list(self.keys())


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
    return ri.run(db_after, fixtures, stage="after", before=ri.before_index(before),
                  existing=set(db_after.list_collection_names()))


def test_an_intact_restore_passes_and_app_checks_are_never_counted_as_passes():
    after = _both(_db(), _db())
    assert after["passed"] is True
    results = {f["id"]: f["result"] for f in after["fixtures"]}
    # A fixture with an app half never reads "pass": its app half is still to do.
    assert results == {"F2": "stored pass; app not checked", "F1": "pass", "F6": "not checked here"}
    assert after["fixtures"][0]["app_check"]["result"] == "not checked here"
    assert (after["stored_checks"], after["app_checks_pending"]) == (3, 2)


def test_a_changed_field_a_sent_notice_and_an_outbox_row_each_fail():
    restored = _db()
    restored["leasee_grants"].rows[0]["effective_until"] = "2027-01-01T00:00:00+00:00"
    restored["notice_dispatches"].rows[0].update({"state": "sent", "sent_at": "now"})
    restored["email_outbox"].rows.append({"ref_id": "rr-invoice-1"})
    after = _both(_db(), restored)
    assert after["passed"] is False
    problems = [p for f in after["fixtures"] for c in f["checks"] for p in c.get("problems", [])]
    assert any("effective_until changed" in p for p in problems)
    assert any('state is "sent"' in p for p in problems)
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
    with pytest.raises(ri.Refused):
        ri.check_target(uri, None)


@pytest.mark.parametrize("uri", [
    "mongodb://127.0.0.1#,evil.example.com:27017/",       # urlsplit would see only 127.0.0.1
    "mongodb://127.0.0.1?,evil.example.com:27017/db",
    "mongodb://127.0.0.1#u:pw@evil.example.com:27017/",   # pymongo connects to evil, as user 127.0.0.1#u
    "mongodb://localhost.evil.example.com:27017",
    "mongodb+srv://u:pw@rr-run2.example.mongodb.net",
    "mongodb+srv://rr-run2.example.mongodb.net#,evil.example.com",
])
def test_a_uri_that_pymongo_reads_as_remote_or_credentialed_is_refused(uri):
    with pytest.raises(ri.Refused):
        ri.check_target(uri, "rr-run2.example.mongodb.net")


def test_credentials_in_a_local_uri_are_refused_for_themselves():
    with pytest.raises(ri.Refused, match="user or password"):
        ri.check_target("mongodb://user:pw@127.0.0.1:27017", None)


def test_a_named_host_and_local_hosts_are_accepted_and_a_single_local_host_is_reached_directly():
    assert ri.check_target("mongodb://127.0.0.1:27017", None) == {"directConnection": True}
    assert ri.check_target("mongodb://localhost:27018", None) == {"directConnection": True}
    assert ri.check_target("mongodb://[::1]:27017/db?authSource=admin", None) == {"directConnection": True}
    assert ri.check_target("mongodb://127.0.0.1:27017,127.0.0.1:27018", None) == {}
    assert ri.check_target("mongodb+srv://rr-run2.example.mongodb.net", "rr-run2.example.mongodb.net") == {}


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
        with pytest.raises(ri.Refused):
            ri.check_read_only(client)


def test_main_runs_both_stages_end_to_end(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    dbs = {"source": _db(), "restored": _db()}
    dbs["restored"]["notice_dispatches"].rows[0]["state"] = "sent"

    class _Client:
        def __init__(self, uri, **kwargs):
            assert "password" not in kwargs and kwargs.get("directConnection") is True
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
    assert "F1: fail" in out and "F2: stored pass; app not checked" in out and "F6: not checked here" in out
    assert "app checks still to do: 2" in out


def test_main_refuses_an_after_stage_without_its_before_record(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(spec),
                    "--stage", "after", "--out", str(tmp_path / "a.json")]) == 2


# Review of cd1dd854.

def test_a_spec_of_app_checks_alone_is_refused():
    with pytest.raises(ri.SpecError, match="no stored checks"):
        ri.validate_spec({"fixtures": [{"id": "F6", "app_check": "jobs off"}]})


@pytest.mark.parametrize("expect", [
    {"_id": {"unchanged": True}},
    {"_id.x": {"exists": True}},
    {"$where": {"exists": True}},
    {"a.$": {"exists": True}},
    {"a": {"exists": True}, "a.b": {"exists": True}},   # overlapping paths collide in a projection
])
def test_an_expectation_that_cannot_be_read_faithfully_is_refused(expect):
    with pytest.raises(ri.SpecError):
        ri.validate_spec({"fixtures": [{"id": "F1", "checks": [
            {"collection": "c", "match": {"id": "rr-1"}, "expect": expect}]}]})


def test_a_restore_that_changes_a_type_fails_even_when_the_text_looks_the_same():
    from datetime import datetime as _dt
    spec = {"fixtures": [{"id": "F3", "checks": [{"collection": "receipts", "match": {"id": "rr-r-1"},
            "expect": {"until": {"unchanged": True}, "n": {"unchanged": True}, "flag": {"unchanged": True}}}]}]}
    source, restored = _DB(), _DB()
    source["receipts"] = _Coll([{"id": "rr-r-1", "until": _dt(2026, 1, 1), "n": 5, "flag": True}])
    restored["receipts"] = _Coll([{"id": "rr-r-1", "until": "2026-01-01 00:00:00", "n": 5.0, "flag": 1}])
    after = _both(source, restored, spec)
    problems = after["fixtures"][0]["checks"][0]["problems"]
    assert after["passed"] is False and len(problems) == 3
    assert any('until changed: {"$date"' in p and '-> "2026-01-01 00:00:00"' in p for p in problems)
    assert any('{"$numberInt": "5"} -> {"$numberDouble": "5.0"}' in p for p in problems)


@pytest.mark.parametrize("stored,want,ok", [
    (True, True, True), (1, True, False), (True, 1, False), (5, 5, True), (5.0, 5, False), ("5", 5, False),
    (__import__("bson").Int64(5), 5, True),                                   # a 64-bit int is still the spec's 5
    (__import__("datetime").datetime(2026, 1, 1), {"$date": "2026-01-01T00:00:00Z"}, True),
    (__import__("datetime").datetime(2026, 1, 1), "2026-01-01T00:00:00Z", False),  # a string is not a date
])
def test_equals_compares_type_as_well_as_value(stored, want, ok):
    spec = {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "match": {"id": "rr-1"},
            "expect": {"v": {"equals": want}}}]}]}
    db = _DB()
    db["c"] = _Coll([{"id": "rr-1", "v": stored}])
    assert _both(db, db, spec)["passed"] is ok


def test_a_check_on_a_collection_the_target_lacks_fails_instead_of_counting_zero():
    spec = {"fixtures": [{"id": "F1", "checks": [{"collection": "emial_outbox", "count": {"ref_id": "rr-invoice-1"},
                                                  "expect_count": 0}]}]}
    after = _both(_db(), _db(), spec)
    assert after["passed"] is False
    assert "no collection 'emial_outbox'" in after["fixtures"][0]["checks"][0]["problems"][0]


def test_a_before_record_from_another_spec_or_stage_is_refused(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")
    digest = ri.spec_digest(spec.read_bytes())
    with pytest.raises(ri.Refused, match="different spec"):
        ri.check_before_record({"stage": "before", "spec_sha256": "0" * 64}, digest)
    with pytest.raises(ri.Refused, match="not a before-stage"):
        ri.check_before_record({"stage": "after", "spec_sha256": digest}, digest)
    ri.check_before_record({"stage": "before", "spec_sha256": digest}, digest)
    other = tmp_path / "before.json"
    other.write_text(json.dumps({"stage": "before", "spec_sha256": "0" * 64, "fixtures": []}), encoding="utf-8")
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(spec), "--stage", "after",
                    "--before", str(other), "--out", str(tmp_path / "a.json")]) == 2


def test_a_target_that_cannot_be_read_exits_2_not_1(tmp_path, monkeypatch):
    from pymongo.errors import ServerSelectionTimeoutError
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(SPEC), encoding="utf-8")

    class _Down:
        def __init__(self, *a, **k):
            self.admin = self

        def command(self, name):
            raise ServerSelectionTimeoutError("no server")

    import pymongo
    monkeypatch.setattr(pymongo, "MongoClient", _Down)
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(spec), "--stage", "before",
                    "--out", str(tmp_path / "b.json")]) == 2
    assert ri.main(["--uri", "mongodb://127.0.0.1:27017", "--db", "rr", "--spec", str(tmp_path / "missing.json"),
                    "--stage", "before", "--out", str(tmp_path / "b.json")]) == 2


# Re-review of b6de89bd: nested types and paths through arrays.

def test_unchanged_sees_a_type_change_inside_a_sub_document_or_a_list():
    from datetime import datetime as _dt
    spec = {"fixtures": [{"id": "F3", "checks": [{"collection": "c", "match": {"id": "rr-1"},
            "expect": {"terms": {"unchanged": True}, "dates": {"unchanged": True}, "lines": {"unchanged": True}}}]}]}
    source, restored = _DB(), _DB()
    source["c"] = _Coll([{"id": "rr-1", "terms": {"until": _dt(2026, 1, 1)}, "dates": [_dt(2026, 1, 1)],
                          "lines": [{"amount": 5, "status": "open"}]}])
    restored["c"] = _Coll([{"id": "rr-1", "terms": {"until": "2026-01-01 00:00:00"}, "dates": ["2026-01-01 00:00:00"],
                            "lines": [{"amount": 999, "status": "sent"}]}])
    after = _both(source, restored, spec)
    assert after["passed"] is False and len(after["fixtures"][0]["checks"][0]["problems"]) == 3


def test_a_path_through_an_array_fails_instead_of_reading_as_missing():
    spec = {"fixtures": [{"id": "F3", "checks": [{"collection": "c", "match": {"id": "rr-1"},
            "expect": {"lines.amount": {"unchanged": True}, "lines.status": {"exists": False}}}]}]}
    db = _DB()
    db["c"] = _Coll([{"id": "rr-1", "lines": [{"amount": 5, "status": "sent"}]}])
    after = _both(db, db, spec)
    problems = after["fixtures"][0]["checks"][0]["problems"]
    assert after["passed"] is False and len(problems) == 2
    assert all("crosses an array" in p or "crossed an array" in p for p in problems)


def test_a_before_record_that_is_not_an_object_is_refused():
    with pytest.raises(ri.Refused):
        ri.check_before_record(["not", "an", "object"], "0" * 64)


# Re-review of 63b489e2: typed spec values must parse before anything runs.

@pytest.mark.parametrize("rule", [{"equals": {"$date": "x"}}, {"equals": {"$date": "not-a-date"}},
                                  {"in": [{"$oid": "zz"}]}, {"in": ["ok", {"$numberDecimal": "abc"}]}])
def test_a_malformed_typed_value_is_refused_with_the_spec(rule):
    with pytest.raises(ri.SpecError, match="not valid extended JSON"):
        ri.validate_spec({"fixtures": [{"id": "F1", "checks": [
            {"collection": "c", "match": {"id": "rr-1"}, "expect": {"at": rule}}]}]})


def test_unchanged_sees_a_reordered_sub_document():
    from bson import SON
    spec = {"fixtures": [{"id": "F1", "checks": [{"collection": "c", "match": {"id": "rr-1"},
            "expect": {"terms": {"unchanged": True}}}]}]}
    source, restored = _DB(), _DB()
    source["c"] = _Coll([{"id": "rr-1", "terms": SON([("a", 1), ("b", 2)])}])
    restored["c"] = _Coll([{"id": "rr-1", "terms": SON([("b", 2), ("a", 1)])}])
    assert _both(source, restored, spec)["passed"] is False
