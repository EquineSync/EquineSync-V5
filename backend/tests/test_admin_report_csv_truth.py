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
* CT8  groups that end up under one label are added together, in the file and on the screen: a facility with no
       stored status counts as active beside the ones stored as active.
* CT9  the file and the screen give the same number for every metric both of them have.
* CT10 only what is inside the window counts as new.
       And only a person waiting for review, or a refused action, counts as one.
* CT11 the file is named after the window that was read, not after the text that asked for it.
"""
from __future__ import annotations

import csv
import io

import pytest

from test_admin_portal_observed_vs_zero_p01g import _client, _db, _fail

NOT_AVAILABLE = "not available"
LONG_AGO = "2001-01-01T00:00:00+00:00"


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


def test_ct5_a_breakdown_that_stops_halfway_is_not_shown_on_the_screen():
    db = _seeded(stop_after=1)
    db.barns.rows.append({**db.barns.rows[0], "id": "b2", "status": "suspended"})
    screen = _screen(db, "facilities")
    assert screen["facilities_by_status"] is None and "facilities_by_status" in screen["_unavailable"]


@pytest.mark.parametrize("kind,collection,method", [("usage", None, None), ("usage", "horses", "count_documents"),
                                                    ("users", "users", "aggregate")],
                         ids=["whole", "missing-a-count", "missing-a-breakdown"])
def test_ct6_the_audit_row_says_whether_anything_was_missing(written, kind, collection, method):
    db = _seeded()
    if collection:
        _fail(db, collection, method)
    _report(db, kind)
    rows = [w for w in written if w["action"] == "admin.portal.read.reports.export"]
    assert len(rows) == 1 and rows[0]["metadata"]["partial"] is bool(collection)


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


def _screen(db, kind: str) -> dict:
    r = _client(db).get(f"/api/admin/portal/reports/{kind}?window=30d")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _mixed():
    """Labels that meet: no status beside a stored one, and two Stripe-shaped plans that scrub to one label.
    And rows from before the window, so a report that forgot it gives another number."""
    db = _seeded()
    barn, sub = db.barns.rows[0], db.subscriptions.rows[0]
    db.barns.rows[:] = [{**barn, "id": "b1", "status": None}, {**barn, "id": "b2", "status": None},
                        {**barn, "id": "b3", "status": "active"}, {**barn, "id": "b4", "status": "suspended", "created_at": LONG_AGO}]
    db.subscriptions.rows[:] = [
        {**sub, "id": "s1", "status": None, "plan_tier_code": "sub_PLANT0123456789abcdef"},
        {**sub, "id": "s2", "status": "unknown", "plan_tier_code": "sub_PLANT9876543210fedcba"},
        {**sub, "id": "s3", "status": "active", "plan_tier_code": "professional", "created_at": LONG_AGO}]
    db.users.rows.append({**db.users.rows[-1], "id": "old", "created_at": LONG_AGO})
    db.audit_log.rows[:] = _audited(sub["created_at"])
    return db


def _audited(recent):
    """Two that went through, one refused, and one refused long ago."""
    return [{"id": f"a{i}", "ts": ts, "outcome": outcome} for i, (ts, outcome) in enumerate(
        ((recent, "success"), (recent, "success"), (recent, "denied"), (LONG_AGO, "denied")))]


def test_ct8_the_file_adds_groups_under_one_label_together():
    status = {k: v for k, v in _report(_mixed(), "facilities").items() if k.startswith("status_")}
    assert status == {"status_active": "3", "status_suspended": "1"}


def test_ct8_the_screen_adds_groups_under_one_label_together():
    assert _screen(_mixed(), "facilities")["facilities_by_status"] == {"active": 3, "suspended": 1}
    plans = _screen(_mixed(), "subscriptions")
    assert plans["by_status"] == {"unknown": 2, "active": 1}
    assert plans["by_tier"]["professional"] == 1 and sorted(plans["by_tier"].values()) == [1, 2]
    assert "PLANT" not in str(plans), "a Stripe-shaped plan is scrubbed on the screen as it is in the file"


# The report, then the screen's plain numbers and its breakdowns, each with the name the file gives it.
SHARED = [
    ("usage", {name: f"{name}_30d" for name in ("new_users", "new_facilities", "new_horses", "audit_events",
                                                "denied_events", "new_support_tickets")}, {}),
    ("subscriptions", {"total": "total_subscriptions", "new_in_window": "new_subscriptions_30d"},
     {"by_status": "status_", "by_tier": "tier_"}),
    ("facilities", {"total_facilities": "total_facilities", "new_facilities_in_window": "new_facilities_30d"},
     {"facilities_by_status": "status_"}),
]


@pytest.mark.parametrize("kind,numbers,breakdowns", SHARED, ids=[s[0] for s in SHARED])
def test_ct9_the_file_and_the_screen_agree(kind, numbers, breakdowns):
    db = _mixed()
    screen = _screen(db, kind)
    shown = {in_file: str(screen[name]) for name, in_file in numbers.items()}
    for name, prefix in breakdowns.items():
        shown.update({f"{prefix}{label}": str(n) for label, n in screen[name].items()})
    assert _report(db, kind) == shown


def test_ct10_only_what_is_inside_the_window_is_new():
    db = _seeded()
    before = _report(db, "users")
    db.users.rows.append({**db.users.rows[-1], "id": "old", "created_at": LONG_AGO})
    after = _report(db, "users")
    assert int(after["total_users"]) == int(before["total_users"]) + 1
    assert after["new_users_30d"] == before["new_users_30d"] == "1"


def test_ct10_only_people_waiting_and_refused_actions_are_counted_as_such():
    db = _seeded()
    person = db.users.rows[-1]
    db.users.rows.append({**person, "id": "waiting", "role_status": "pending_review"})
    db.audit_log.rows[:] = _audited(person["created_at"])
    assert _report(db, "users")["pending_review_users"] == "1"
    usage = _report(db, "usage")
    assert (usage["audit_events_30d"], usage["denied_events_30d"]) == ("3", "1")


def test_ct11_the_file_is_named_after_the_window_that_was_read():
    r = _client(_seeded()).get("/api/admin/portal/reports/export.csv?type=users&window=30D%0A")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == 'attachment; filename="equinesync-users-30d.csv"'
    assert "new_users_30d," in r.text
