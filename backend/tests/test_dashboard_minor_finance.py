"""Provider-free route regression for the dashboard's FD41 financial boundary."""
import asyncio
from datetime import date, timedelta

import httpx
import pytest
from fastapi import FastAPI

from routes.dashboard import build_router


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, *args, **kwargs):
        return self.rows

    async def __aiter__(self):
        # The summary reads the lesson starts as a stream (async for), with no row cap.
        for row in self.rows:
            yield row


class Collection:
    def __init__(self, name, calls):
        self.name, self.calls = name, calls

    async def find_one(self, query, projection=None):
        if self.name == "account_memberships":   # the pulse's left-this-barn read: no such row here
            return None
        if self.name == "barn_visibility_policies":   # the pulse's policy read (no policy row: siloed)
            assert query == {"barn_id": "barn-a"}
            return None
        assert query == {"id": "barn-a"}
        return {"id": "barn-a", "status": "active", "timezone": "America/New_York"}

    async def count_documents(self, query):
        self.calls.append((self.name + ":count", query, None))   # every read is seen, not only find()
        assert query["barn_id"] == "barn-a"
        return 2 if self.name == "horses" else 1

    def find(self, query, projection=None):
        self.calls.append((self.name, query, projection))
        if self.name == "horses" and set(query) == {"removed_custodian_user_ids"}:
            # FD-27 (#1187): a removal is found in any barn the horse has been in, so this one read isn't barn-scoped.
            # Nobody is removed in this fixture.
            return Cursor([])
        assert query["barn_id"] == "barn-a"
        if self.name == "lessons":
            # FF-01-R003: the summary reads the lesson starts from two days before the barn's day to three after, by
            # the written date, and counts those on the day. One lesson: noon, barn time, on the day it asked about.
            # The window is the one GET /lessons?day= reads (#1749): the same five days as dashed dates and, for ISO's
            # basic form, as compact dates of text.
            assert projection == {"_id": 0, "start_time": 1}
            assert set(query) == {"barn_id", "$or"}
            dashed, basic = (branch["start_time"] for branch in query["$or"])
            day = date.fromisoformat(dashed["$gte"]) + timedelta(days=2)
            first, last = day - timedelta(days=2), day + timedelta(days=3)
            assert dashed == {"$gte": first.isoformat(), "$lt": last.isoformat()}
            assert basic == {"$type": "string", "$gte": first.strftime("%Y%m%d"), "$lt": last.strftime("%Y%m%d")}
            return Cursor([{"start_time": f"{day.isoformat()}T12:00:00"}])
        if self.name == "invoices":
            if "credit_for_invoice_id" in query:
                assert query["status"] == "credit"
                return Cursor([])
            assert query == {"barn_id": "barn-a", "status": {"$in": ["open", "overdue"]}}
            assert projection == {"_id": 0}
            return Cursor([{"id": "bill-1", "barn_id": "barn-a", "status": "open", "due_date": "2020-01-01", "total": 695.0},
                           {"id": "bill-2", "barn_id": "barn-a", "status": "open", "due_date": "2020-01-01", "total": 100.0}])
        return Cursor([{"wellness_score": 70}, {"wellness_score": 90}])


class DB:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return Collection(name, self.calls)

    def __getitem__(self, name):
        return Collection(name, self.calls)


def read_summary(role, status, **extra):
    db = DB()
    user = {"id": "synthetic-user", "barn_id": "barn-a", "home_barn_id": "barn-a", "role": role, **extra}
    if status is not None:
        user["minor_status"] = status

    async def current_user():
        return user

    app = FastAPI()
    app.include_router(build_router(db, current_user, "synthetic-tenant"), prefix="/api")

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as client:
            response = await client.get("/api/dashboard/summary")
            assert response.status_code == 200
            return response.json()

    return asyncio.run(call()), db.calls


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13", "unknown", " UNKNOWN "])
def test_minor_and_unknown_operational_accounts_keep_care_metrics_but_never_load_finance(role, status):
    result, calls = read_summary(role, status)
    assert result["overdue_amount"] == 0
    assert result["overdue_invoices"] == 0
    assert not any(name == "invoices" for name, _, _ in calls)
    assert result["total_horses"] == 2
    assert result["feed_pending"] == 1
    assert result["lessons_today"] == 1
    assert result["avg_wellness"] == 80
    assert result["_source"] == "engine"


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
@pytest.mark.parametrize("status", ["adult", None])
def test_existing_adult_management_financial_scope_is_preserved(role, status):
    result, calls = read_summary(role, status)
    assert result["overdue_amount"] == 795.0
    assert result["overdue_invoices"] == 2
    assert sum(name == "invoices" for name, _, _ in calls) == 2
    assert result["total_horses"] == 2


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider", "trainer", "groom"])
def test_nonmanagement_adults_do_not_gain_facility_financial_totals(role):
    result, calls = read_summary(role, "adult")
    assert result["overdue_amount"] == 0
    assert result["overdue_invoices"] == 0
    assert not any(name == "invoices" for name, _, _ in calls)
    # The lead's ruling (14 Nov 2026): staff read the horse count; an owner-safe role reads it only when the barn's
    # visibility policy shares it, and this fixture has no policy (siloed).
    assert result["total_horses"] == (2 if role in ("trainer", "groom") else None)


@pytest.mark.parametrize("platform_role", ["super_admin", "platform_admin", "support_admin", "billing_admin",
                                           "read_only_auditor"])
def test_a_platform_account_reads_the_summary_as_its_role_in_the_barn_even_on_a_privileged_session(platform_role):
    """The lead's ruling on #1540: there is no platform exception. "Staff unchanged" means the barn's staff roles, not
    EquineSync's platform accounts: a platform account whose role in the barn is horse_owner reads the withheld body,
    privileged session or not (an assist read has its own route, with a stated reason and an audit entry)."""
    from privileged_session_support import proven_verdict
    for extra in ({"_privileged_session": proven_verdict()}, {}):
        result, calls = read_summary("horse_owner", "adult", platform_role=platform_role, **extra)
        assert result["total_horses"] is None and result["feed_pending"] is None and result["meds_due"] is None
        assert result["visibility"] == {"scope": "owner_safe", "policy": "siloed", "total_horses": False}
        # The lead's reviewer on #1540: the fake now records count reads too, so this can fail. Only the policy and
        # nothing barn-wide is read (with the count withheld, not even the horses).
        read = {name.split(":")[0] for name, _, _ in calls}
        assert not read & {"tasks", "task_completions", "injuries", "incidents", "invoices", "horses", "lessons",
                           "service_requests"}, read
