"""ADM-043: the downloaded admin report says what the screen says.

The screen shows a count it could not read as unavailable (P01-G). The CSV wrote 0 for it, and grouped
subscriptions by `tier`, a field no subscription writer sets, so every plan read "unknown".

* CT1  a count that could not be read says "not available", never 0; the others are still there.
* CT2  a real zero is still 0.
* CT3  plans are grouped by `plan_tier_code`, as on the screen.
* CT4  a breakdown that could not be read is one "not available" line, not a missing one and not a failed file.
* CT5  a breakdown that stops halfway leaves none of its lines, which would read as the whole of it.
* CT6  the export's audit row says whether anything was missing.
* CT7  a Stripe-shaped plan or status never reaches the file.
"""
from __future__ import annotations

import csv
import io

import pytest

from test_admin_portal_observed_vs_zero_p01g import _client, _db, _fail

NOT_AVAILABLE = "not available"


@pytest.fixture(autouse=True)
def written(monkeypatch):
    """The export is a fail-closed read: with no record of the view there is no file. Both writers are stood in for."""
    rows = []

    async def record(**kwargs):
        rows.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record)
    return rows


class _Grouped:
    """What `[{"$group": {"_id": "$field", "n": {"$sum": 1}}}]` returns over the fake's rows."""

    def __init__(self, rows, pipeline, stop_after=None):
        field = pipeline[0]["$group"]["_id"].lstrip("$")
        counts = {}
        for row in rows:
            counts[row.get(field)] = counts.get(row.get(field), 0) + 1
        self._out = iter([{"_id": key, "n": n} for key, n in counts.items()])
        self._left = stop_after

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._left == 0:
            raise RuntimeError("the read stopped")
        if self._left is not None:
            self._left -= 1
        try:
            return next(self._out)
        except StopIteration:
            raise StopAsyncIteration from None


def _seeded(stop_after=None):
    db = _db()
    for name in ("users", "barns", "subscriptions"):
        coll = db[name]
        coll.aggregate = lambda pipeline, _rows=coll.rows: _Grouped(_rows, pipeline, stop_after)
    return db


def _report(db, kind: str) -> dict:
    r = _client(db).get(f"/api/admin/portal/reports/export.csv?type={kind}&window=30d")
    assert r.status_code == 200, r.text[:300]
    lines = list(csv.reader(io.StringIO(r.text)))
    assert lines[0] == ["metric", "value"]
    assert len({line[0] for line in lines}) == len(lines), "each line is there once"
    return dict(lines[1:])


# The report, the collection whose counts fail, the lines that must say so, and one that must still be a number.
COUNTS = [
    ("users", "users", ["total_users", "new_users_30d", "pending_review_users"], "role_horse_owner"),
    ("facilities", "barns", ["total_facilities", "new_facilities_30d"], "status_active"),
    ("subscriptions", "subscriptions", ["total_subscriptions", "new_subscriptions_30d"], "status_active"),
    ("usage", "users", ["new_users_30d"], "new_horses_30d"),
    ("usage", "barns", ["new_facilities_30d"], "new_horses_30d"),
    ("usage", "horses", ["new_horses_30d"], "new_users_30d"),
    ("usage", "audit_log", ["audit_events_30d", "denied_events_30d"], "new_horses_30d"),
    ("usage", "support_tickets", ["new_support_tickets_30d"], "new_horses_30d"),
]


@pytest.mark.parametrize("kind,collection,lost,kept", COUNTS, ids=[f"{k}-{c}" for k, c, _, _ in COUNTS])
def test_ct1_a_count_that_could_not_be_read_says_so(kind, collection, lost, kept):
    db = _seeded()
    _fail(db, collection, "count_documents")
    report = _report(db, kind)
    assert {name: report.get(name) for name in lost} == {name: NOT_AVAILABLE for name in lost}
    assert int(report[kept]) >= 1


def test_ct2_a_real_zero_is_still_zero():
    db = _seeded()
    db.support_tickets.rows.clear()
    report = _report(db, "usage")
    assert report["new_support_tickets_30d"] == "0"
    assert NOT_AVAILABLE not in report.values()


def test_ct3_plans_are_grouped_by_the_field_the_screen_uses():
    db = _seeded()
    row = db.subscriptions.rows[0]
    db.subscriptions.rows[:] = [
        {**row, "id": "s1", "plan_tier_code": "starter_barn"}, {**row, "id": "s2", "plan_tier_code": "starter_barn"},
        {**row, "id": "s3", "plan_tier_code": "professional"}, {**row, "id": "s4", "plan_tier_code": None}]
    tiers = {k: v for k, v in _report(db, "subscriptions").items() if k.startswith("tier_")}
    assert tiers == {"tier_starter_barn": "2", "tier_professional": "1", "tier_unknown": "1"}


BREAKDOWNS = [
    ("users", "users", ["role_breakdown"], ("role_",), "total_users"),
    ("facilities", "barns", ["status_breakdown"], ("status_",), "total_facilities"),
    ("subscriptions", "subscriptions", ["status_breakdown", "tier_breakdown"], ("status_", "tier_"), "total_subscriptions"),
]


@pytest.mark.parametrize("kind,collection,lost,prefixes,kept", BREAKDOWNS, ids=[b[0] for b in BREAKDOWNS])
def test_ct4_a_breakdown_that_could_not_be_read_is_one_line(kind, collection, lost, prefixes, kept):
    db = _seeded()
    _fail(db, collection, "aggregate")
    report = _report(db, kind)
    assert {k: v for k, v in report.items() if k.startswith(prefixes)} == {name: NOT_AVAILABLE for name in lost}
    assert int(report[kept]) >= 1


def test_ct5_a_breakdown_that_stops_halfway_leaves_none_of_its_lines():
    db = _seeded(stop_after=1)
    db.users.rows.append({"id": "u2", "role": "trainer", "created_at": db.users.rows[-1]["created_at"]})
    report = _report(db, "users")
    assert {k: v for k, v in report.items() if k.startswith("role_")} == {"role_breakdown": NOT_AVAILABLE}


@pytest.mark.parametrize("fails", [False, True], ids=["whole", "missing-a-count"])
def test_ct6_the_audit_row_says_whether_anything_was_missing(written, fails):
    db = _seeded()
    if fails:
        _fail(db, "horses", "count_documents")
    _report(db, "usage")
    rows = [w for w in written if w["action"] == "admin.portal.read.reports.export"]
    assert len(rows) == 1 and rows[0]["metadata"]["partial"] is fails


@pytest.mark.parametrize("field", ["plan_tier_code", "status"])
def test_ct7_a_stripe_shaped_label_never_reaches_the_file(field):
    db = _seeded()
    planted = "sub_PLANT0123456789abcdef"
    db.subscriptions.rows[0][field] = planted
    r = _client(db).get("/api/admin/portal/reports/export.csv?type=subscriptions&window=30d")
    assert r.status_code == 200
    assert planted not in r.text and "PLANT" not in r.text
    prefix = {"plan_tier_code": "tier_", "status": "status_"}[field]
    assert len([line for line in r.text.splitlines() if line.startswith(prefix)]) == 1, "the line is still there"
