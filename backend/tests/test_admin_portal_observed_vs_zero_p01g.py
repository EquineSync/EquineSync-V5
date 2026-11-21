"""P01-G (ADM-009): a failed read is unavailable, not zero; configured is not observed.

APG-00 findings S6 and S8: the dashboard KPIs and the three reports turned a
failed query into 0 (with only a `_partial` flag), and the integrations page
derived "healthy" from configuration (a key present, a flag defaulting to
true, a hard-coded `configured: True`) even when its observation query had
failed. These tests run the real admin-portal router over a fake database
whose individual reads can be made to fail, and pin:

* OZ-1..OZ-4  dashboard KPIs: a failed metric is null, named in `_unavailable`,
             (OZ-3's MRR read is the P01-F contract's `find`, not an aggregation)
             counted in `_coverage`, `_partial` is true, and no 0 is substituted;
             all-good is fully covered; a partial result is not cached.
* OZ-5..OZ-7  reports usage / subscriptions / facilities: the same, including
             null (not {}) for a failed distribution.
* OZ-8..OZ-13 integrations: stripe / webhooks / resend / jobs labels from the
             four facts (configured, observed_ok, has_observation, attention);
             a failed slug is listed as unavailable rather than dropped;
             `configured` for webhooks comes from the signing secret.
* OZ-14      health_label truth table.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402

from routes.admin_portal import build_router  # noqa: E402
from routes.admin_portal import dashboard as dashboard_mod  # noqa: E402
from routes.admin_portal._observations import (  # noqa: E402
    ATTENTION, CONFIGURED_UNOBSERVED, HEALTHY, NOT_CONFIGURED, UNAVAILABLE, MetricSet, health_label,
)
from routes import subscriptions_webhook_handlers as producer  # noqa: E402

PLATFORM = {"id": "es-platform", "role": "horse_owner", "platform_role": "platform_admin", "_privileged_session": proven_verdict(), "barn_id": "hq",
            "email": "p@equinesync.test", "full_name": "Platform"}


class _Boom(Exception):
    pass


class _Failing:
    """Wraps a fake collection; the named async methods raise."""

    def __init__(self, inner, methods):
        self._inner = inner
        self._methods = set(methods)

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if name in self._methods:
            if name in ("aggregate", "find"):
                def agg(*a, **k):
                    raise _Boom(f"{name} down")
                return agg

            async def boom(*a, **k):
                raise _Boom(f"{name} down")
            return boom
        return attr


class _Agg:
    def __init__(self, rows):
        self.rows = rows

    def __aiter__(self):
        self._it = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None


class _SortedFindOne:
    """The shared fake's find_one takes no sort=; the integration reads use sort and projection."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def find_one(self, query, projection=None, sort=None, **_):
        rows = [r for r in self._inner.rows if all(r.get(k) == v for k, v in (query or {}).items())]
        if sort:
            for field, direction in reversed(sort):
                rows.sort(key=lambda r: str(r.get(field) or ""), reverse=direction < 0)
        if not rows:
            return None
        row = dict(rows[0])
        if projection:
            keep = {k for k, v in projection.items() if v and k != "_id"}
            row = {k: v for k, v in row.items() if k in keep} if keep else row
        return row


def _db() -> _RichDB:
    db = _RichDB()
    # Seeded inside every report window (30d, 7d): yesterday, from the clock, not a fixed date. A fixed
    # 2026-10-14 left the 30-day window at 13 Nov 2026 00:00Z and failed every gate from then on.
    recent = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    colls = object.__getattribute__(db, "_colls")
    colls["billing_events"] = _SortedFindOne(db["billing_events"])
    db.users.rows += [dict(PLATFORM), {"id": "u1", "role": "horse_owner", "created_at": recent}]
    # P01-F (D-01c, R-461-02): the counted business is the billing workspace;
    # the KPI row's workspace is classified so its value is counted.
    db.barns.rows += [{"id": "b1", "status": "active", "population": "customer",
                       "created_at": recent}]
    db.horses.rows += [{"id": "h1", "barn_id": "b1", "created_at": recent}]
    # P01-F (D-06): the KPI reads the shared contract, so the row carries the
    # evidence an actual value needs (cycle, currency, discount, live mode).
    db.subscriptions.rows += [{"id": "s1", "status": "active", "amount_cents": 1499, "tier": "basic",
                               "plan_tier_code": "basic", "billing_cycle": "monthly", "currency": "usd",
                               "recurring_discount_cents": 0, "provider_livemode": True, "barn_id": "b1",
                               "created_at": recent}]
    db.support_tickets.rows += [{"id": "t1", "created_at": recent}]
    return db


def _fail(db, coll: str, *methods: str) -> None:
    colls = object.__getattribute__(db, "_colls")
    colls[coll] = _Failing(db[coll], methods)


def _client(db) -> TestClient:
    async def get_current_user():
        return dict(PLATFORM)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit_and_cache(monkeypatch):
    async def record(**kwargs):
        return None

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr(dashboard_mod, "_KPI_CACHE", {"ts": 0.0, "data": None})
    yield


def _ok_event(db, event_id: str, created: str, processed: str) -> None:
    """A billing event the way the webhook handler leaves it: STATUS_OK with its own processed_at."""
    db.billing_events.rows.append({"stripe_event_id": event_id, "processing_status": producer.STATUS_OK,
                                   "event_created_at": created, "processed_at": processed})


def _aggregate_ok(rows):
    def agg(*a, **k):
        return _Agg(rows)
    return agg


# ---------------------------------------------------------------------------
# Dashboard KPIs
# ---------------------------------------------------------------------------

def test_oz1_all_reads_succeed_is_fully_covered():
    db = _db()
    db.subscriptions.aggregate = _aggregate_ok([{"_id": None, "total": 1499}])
    body = _client(db).get("/api/admin/portal/kpis").json()
    assert body["_partial"] is False and body["_unavailable"] == []
    assert body["_coverage"] == {"observed": 11, "expected": 11}
    assert body["users_total"] == 2 and body["mrr_cents"] == 1499
    assert body["_data_through"] and body["_generated_at"]


def test_oz2_a_failed_count_is_null_and_named_not_zero():
    db = _db()
    db.subscriptions.aggregate = _aggregate_ok([{"_id": None, "total": 1499}])
    _fail(db, "horses", "count_documents")
    body = _client(db).get("/api/admin/portal/kpis").json()
    assert body["horses_total"] is None and body["horses_new_7d"] is None
    assert body["_partial"] is True
    assert body["_unavailable"] == ["horses_new_7d", "horses_total"]
    assert body["_coverage"] == {"observed": 9, "expected": 11}
    assert body["users_total"] == 2, "unaffected metrics are still reported"
    assert 0 not in (body["horses_total"], body["horses_new_7d"])


def test_oz3_a_failed_mrr_read_is_null_not_zero():
    # P01-F: the MRR read is the contract's `find` over subscriptions (no
    # aggregation any more); a failure is still null and named, never 0.
    db = _db()
    _fail(db, "subscriptions", "find")
    body = _client(db).get("/api/admin/portal/kpis").json()
    assert body["mrr_cents"] is None and "mrr_cents" in body["_unavailable"]
    assert body["recurring_revenue"] is None
    assert body["subs_active"] == 1, "the count reads on the same collection still succeed"
    assert body["_partial"] is True


def test_oz4_a_partial_result_is_not_cached_but_a_full_one_is():
    db = _db()
    _fail(db, "horses", "count_documents")
    c = _client(db)
    first = c.get("/api/admin/portal/kpis").json()
    assert first["_partial"] is True
    assert dashboard_mod._KPI_CACHE["data"] is None, "partial results are not cached"
    # The collection recovers: the next call re-reads instead of serving the partial result.
    colls = object.__getattribute__(db, "_colls")
    colls["horses"] = colls["horses"]._inner
    db.subscriptions.aggregate = _aggregate_ok([{"_id": None, "total": 1499}])
    second = c.get("/api/admin/portal/kpis").json()
    assert second["_partial"] is False and second["horses_total"] == 1
    assert dashboard_mod._KPI_CACHE["data"] is second or dashboard_mod._KPI_CACHE["data"] == second


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def test_oz5_usage_report_failed_count_is_null():
    db = _db()
    _fail(db, "audit_log", "count_documents")
    body = _client(db).get("/api/admin/portal/reports/usage?window=30d").json()
    assert body["audit_events"] is None and body["denied_events"] is None
    assert body["new_users"] == 1
    assert body["_partial"] is True and body["_unavailable"] == ["audit_events", "denied_events"]
    assert body["_coverage"] == {"observed": 4, "expected": 6}


def test_oz6_subscriptions_report_failed_distribution_is_null_not_empty():
    db = _db()
    _fail(db, "subscriptions", "aggregate")
    body = _client(db).get("/api/admin/portal/reports/subscriptions?window=30d").json()
    assert body["by_status"] is None and body["by_tier"] is None
    assert body["total"] == 1 and body["new_in_window"] == 1
    assert body["_partial"] is True and body["_unavailable"] == ["by_status", "by_tier"]
    assert body["_coverage"] == {"observed": 2, "expected": 4}


def test_oz7_facilities_report_failed_totals_are_null():
    db = _db()
    db.barns.aggregate = _aggregate_ok([{"_id": "active", "n": 1}])
    db.horses.aggregate = _aggregate_ok([{"_id": "b1", "n": 1}])
    _fail(db, "barns", "count_documents")
    body = _client(db).get("/api/admin/portal/reports/facilities?window=30d").json()
    assert body["total_facilities"] is None and body["new_facilities_in_window"] is None
    assert body["facilities_by_status"] == {"active": 1}
    assert body["total_horses"] == 1
    assert body["_partial"] is True
    assert body["_unavailable"] == ["new_facilities_in_window", "total_facilities"]
    assert body["_coverage"] == {"observed": 3, "expected": 5}


# ---------------------------------------------------------------------------
# Integrations: configured is not observed
# ---------------------------------------------------------------------------

def _stripe_env(monkeypatch, configured: bool):
    for k in ("STRIPE_API_KEY", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    if configured:
        monkeypatch.setenv("STRIPE_API_KEY", "sk_test_fixture")


def test_oz8_stripe_configured_with_a_failed_observation_is_unavailable_not_healthy(monkeypatch):
    _stripe_env(monkeypatch, True)
    db = _db()
    _fail(db, "billing_events", "find_one", "count_documents", "aggregate")
    body = _client(db).get("/api/admin/portal/integrations/stripe").json()
    assert body["configured"] is True
    assert body["status_label"] == UNAVAILABLE
    assert body["observed"]["status"] == UNAVAILABLE
    assert set(body["observed"]["unavailable"]) == {"last_successful_event_at", "stale_count", "recent_summaries"}
    assert body["stale_count"] is None and body["recent_summaries"] is None


def test_oz9_stripe_configured_with_nothing_observed_is_configured_unobserved(monkeypatch):
    _stripe_env(monkeypatch, True)
    db = _db()
    db.billing_events.aggregate = _aggregate_ok([])
    body = _client(db).get("/api/admin/portal/integrations/stripe").json()
    assert body["status_label"] == CONFIGURED_UNOBSERVED
    assert body["observed"]["status"] == "ok" and body["observed"]["last_valid_observation_at"] is None
    assert body["stale_count"] == 0


def test_oz10_stripe_healthy_needs_an_observation_and_no_attention(monkeypatch):
    _stripe_env(monkeypatch, True)
    db = _db()
    _ok_event(db, "evt_1", "2026-10-15T01:00:00+00:00", "2026-10-15T01:00:05+00:00")
    db.billing_events.aggregate = _aggregate_ok([{"_id": producer.STATUS_OK, "n": 1}])
    body = _client(db).get("/api/admin/portal/integrations/stripe").json()
    assert body["status_label"] == HEALTHY
    assert body["observed"]["last_valid_observation_at"] == "2026-10-15T01:00:05+00:00", "the handler's processed_at"
    assert body["last_processed_at"] == "2026-10-15T01:00:05+00:00"
    assert body["last_successful_event_at"] == "2026-10-15T01:00:00+00:00", "Stripe's event time, kept for readers"
    db.billing_events.rows.append({"stripe_event_id": "evt_2", "processing_status": producer.STATUS_RETRY_502,
                                   "event_created_at": "2026-10-15T01:01:00+00:00",
                                   "processed_at": "2026-10-15T01:01:02+00:00"})
    body = _client(db).get("/api/admin/portal/integrations/stripe").json()
    assert body["status_label"] == ATTENTION and body["stale_count"] == 1


def test_oz11_stripe_not_configured_is_not_configured_whatever_was_observed(monkeypatch):
    _stripe_env(monkeypatch, False)
    db = _db()
    _ok_event(db, "evt_1", "2026-10-15T01:00:00+00:00", "2026-10-15T01:00:05+00:00")
    db.billing_events.aggregate = _aggregate_ok([{"_id": producer.STATUS_OK, "n": 1}])
    body = _client(db).get("/api/admin/portal/integrations/stripe").json()
    assert body["configured"] is False and body["status_label"] == NOT_CONFIGURED


def test_oz12_webhooks_configured_comes_from_the_signing_secret_and_resend_and_jobs_are_never_healthy(monkeypatch):
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("RESEND_API_KEY", "re_fixture")
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    db = _db()
    c = _client(db)
    wh = c.get("/api/admin/portal/integrations/webhooks").json()
    assert wh["configured"] is False and wh["status_label"] == NOT_CONFIGURED
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_fixture")
    wh = c.get("/api/admin/portal/integrations/webhooks").json()
    assert wh["configured"] is True and wh["status_label"] == CONFIGURED_UNOBSERVED
    _fail(db, "billing_events", "count_documents")
    wh = c.get("/api/admin/portal/integrations/webhooks").json()
    assert wh["status_label"] == UNAVAILABLE and wh["stale_count"] is None
    rs = c.get("/api/admin/portal/integrations/resend").json()
    assert rs["configured"] is True and rs["status_label"] == CONFIGURED_UNOBSERVED
    assert rs["observed"]["last_valid_observation_at"] is None
    jb = c.get("/api/admin/portal/integrations/jobs").json()
    assert jb["configured"] is True and jb["status_label"] == CONFIGURED_UNOBSERVED
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    jb = c.get("/api/admin/portal/integrations/jobs").json()
    assert jb["configured"] is False and jb["status_label"] == "disabled"


def test_oz13_a_slug_whose_status_computation_fails_is_listed_as_unavailable_not_dropped(monkeypatch):
    _stripe_env(monkeypatch, True)
    db = _db()
    from routes.admin_portal import integrations as integ

    real = integ.stripe_configured

    def boom():
        raise _Boom("config read failed")
    monkeypatch.setattr(integ, "stripe_configured", boom)
    try:
        body = _client(db).get("/api/admin/portal/integrations").json()
    finally:
        monkeypatch.setattr(integ, "stripe_configured", real)
    rows = {r["slug"]: r for r in body["items"]}
    assert set(rows) == {"stripe", "resend", "webhooks", "jobs"} and body["total"] == 4
    assert rows["stripe"]["status_label"] == UNAVAILABLE and rows["stripe"]["configured"] is None
    assert rows["stripe"]["observed"]["status"] == UNAVAILABLE


# ---------------------------------------------------------------------------
# The rule itself
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("configured,observed_ok,has_obs,attention,expected", [
    (False, True, True, False, NOT_CONFIGURED),
    (False, False, False, True, NOT_CONFIGURED),
    (True, False, True, False, UNAVAILABLE),
    (True, False, False, True, UNAVAILABLE),
    (True, True, True, True, ATTENTION),
    (True, True, False, True, ATTENTION),
    (True, True, False, False, CONFIGURED_UNOBSERVED),
    (True, True, True, False, HEALTHY),
])
def test_oz14_health_label_truth_table(configured, observed_ok, has_obs, attention, expected):
    assert health_label(configured=configured, observed_ok=observed_ok, has_observation=has_obs,
                        attention=attention) == expected


def test_oz14b_disabled_label_for_jobs():
    assert health_label(configured=False, observed_ok=True, has_observation=False, attention=False,
                        not_configured_label="disabled") == "disabled"


# ---------------------------------------------------------------------------
# R-417-01: the producer's own finalize writes the status the readers look for
# ---------------------------------------------------------------------------

def test_oz15_a_row_finalized_by_the_webhook_handler_is_seen_as_a_valid_observation(monkeypatch):
    _stripe_env(monkeypatch, True)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_fixture")
    db = _db()
    # The handler inserts a processing row, then _finalize sets the terminal status and processed_at.
    db.billing_events.rows.append({"stripe_event_id": "evt_real", "processing_status": producer.STATUS_PROCESSING,
                                   "event_created_at": "2026-10-15T02:00:00+00:00",
                                   "processed_at": "2026-10-15T02:00:00+00:00"})
    import asyncio
    asyncio.run(producer._finalize(db, "evt_real", producer.STATUS_OK, summary="fixture", barn_id="b1"))
    row = db.billing_events.rows[-1]
    assert row["processing_status"] == "ok" and row["processed_at"] >= "2026-10-15T02:00:00+00:00"
    db.billing_events.aggregate = _aggregate_ok([{"_id": producer.STATUS_OK, "n": 1}])
    c = _client(db)
    for slug in ("stripe", "webhooks"):
        body = c.get(f"/api/admin/portal/integrations/{slug}").json()
        assert body["status_label"] == HEALTHY, (slug, body["status_label"])
        assert body["observed"]["last_valid_observation_at"] == row["processed_at"]
        assert body["last_successful_event_at"] == "2026-10-15T02:00:00+00:00"
    # A row with the status the old readers looked for is not a producer outcome and is not counted.
    db2 = _db()
    db2.billing_events.rows.append({"stripe_event_id": "evt_x", "processing_status": "processed",
                                    "event_created_at": "2026-10-15T02:00:00+00:00", "processed_at": "2026-10-15T02:00:01+00:00"})
    db2.billing_events.aggregate = _aggregate_ok([])
    assert _client(db2).get("/api/admin/portal/integrations/stripe").json()["status_label"] == CONFIGURED_UNOBSERVED


def test_oz16_retry_statuses_come_from_the_producer_constants():
    assert producer.REPLAY_STATUSES == {producer.STATUS_RETRY_502, producer.STATUS_METADATA_MISSING_RETRYABLE}
    assert producer.STATUS_OK == "ok"


# ---------------------------------------------------------------------------
# R-417-03: no invented data-through
# ---------------------------------------------------------------------------

def _fail_all(db):
    for coll in ("users", "barns", "horses", "subscriptions", "audit_log", "support_tickets", "billing_events"):
        _fail(db, coll, "count_documents", "aggregate", "find_one", "find")


def test_oz17_all_reads_failed_has_no_data_through_but_a_generated_at():
    db = _db()
    _fail_all(db)
    c = _client(db)
    kpis = c.get("/api/admin/portal/kpis").json()
    assert kpis["_coverage"] == {"observed": 0, "expected": 11}
    assert kpis["_data_through"] is None and kpis["_generated_at"]
    assert all(kpis[k] is None for k in ("users_total", "mrr_cents", "approvals_pending"))
    for path, expected in (("usage", 6), ("subscriptions", 4), ("facilities", 5)):
        body = c.get(f"/api/admin/portal/reports/{path}?window=30d").json()
        assert body["_coverage"] == {"observed": 0, "expected": expected}, path
        assert body["_data_through"] is None and body["_generated_at"], path
    assert dashboard_mod._KPI_CACHE["data"] is None, "an all-failed result is not cached"


def test_oz18_partial_and_empty_but_successful_results_keep_a_data_through():
    db = _db()
    db.subscriptions.aggregate = _aggregate_ok([{"_id": None, "total": 1499}])
    _fail(db, "horses", "count_documents")
    partial = _client(db).get("/api/admin/portal/kpis").json()
    assert partial["_coverage"]["observed"] == 9 and partial["_data_through"] == partial["_generated_at"]
    empty = _RichDB()
    empty.users.rows.append(dict(PLATFORM))
    colls = object.__getattribute__(empty, "_colls")
    colls["billing_events"] = _SortedFindOne(empty["billing_events"])
    empty.subscriptions.aggregate = _aggregate_ok([])
    body = _client(empty).get("/api/admin/portal/kpis").json()
    assert body["horses_total"] == 0 and body["mrr_cents"] == 0, "genuine zeros stay zeros"
    assert body["_coverage"] == {"observed": 11, "expected": 11} and body["_data_through"] is not None


def test_oz19_a_cache_hit_keeps_the_cached_observations_timestamps():
    db = _db()
    db.subscriptions.aggregate = _aggregate_ok([{"_id": None, "total": 1499}])
    c = _client(db)
    first = c.get("/api/admin/portal/kpis").json()
    second = c.get("/api/admin/portal/kpis").json()
    assert second["_generated_at"] == first["_generated_at"] and second["_data_through"] == first["_data_through"]


def test_oz19b_metric_set_meta_rules():
    import asyncio
    import logging

    async def ok():
        return 1

    async def boom():
        raise RuntimeError("down")

    async def run(fns):
        ms = MetricSet(logging.getLogger("t"), "t")
        for i, fn in enumerate(fns):
            await ms.get(f"m{i}", fn())
        return ms.meta()
    none = asyncio.run(run([boom, boom]))
    assert none["_data_through"] is None and none["_coverage"] == {"observed": 0, "expected": 2}
    some = asyncio.run(run([ok, boom]))
    assert some["_data_through"] == some["_generated_at"] and some["_coverage"] == {"observed": 1, "expected": 2}
    assert asyncio.run(run([]))["_data_through"] is None


# ---------------------------------------------------------------------------
# N-417-01: subscription health is on the same footing
# ---------------------------------------------------------------------------

def test_oz20_subscription_health_failed_counts_are_null_and_named():
    db = _db()
    _fail(db, "billing_events", "count_documents")
    body = _client(db).get("/api/admin/portal/subscription-health").json()
    assert body["status_counts"]["active"] == 1 and body["provider_counts"]["apple"] == 0
    assert body["webhook_health"] == {"failed_last_24h": None, "stuck_in_retry": None}
    assert body["_partial"] is True
    assert body["_unavailable"] == ["webhook.failed_last_24h", "webhook.stuck_in_retry"]
    assert body["_coverage"] == {"observed": 10, "expected": 12}
    assert body["_data_through"] and body["_generated_at"]
    _fail(db, "subscriptions", "count_documents")
    body = _client(db).get("/api/admin/portal/subscription-health").json()
    assert body["_coverage"] == {"observed": 0, "expected": 12} and body["_data_through"] is None
    assert all(v is None for v in body["status_counts"].values())
