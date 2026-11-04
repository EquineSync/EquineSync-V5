"""FF-37-R012/R013: metric contracts and the first contracted metric."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import metric_contracts as mc
from core.mongo import mongo_client_kwargs
from core.permissions import require_setup_role

STEPS = ["barn", "locations", "review"]
AS_OF = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def test_registered_metrics_satisfy_their_contract():
    assert mc.REGISTRY["adoption.barn_setup_progress"] is mc.SETUP_PROGRESS
    assert set(mc.COMPUTE) == set(mc.REGISTRY)
    for contract in mc.REGISTRY.values():
        assert mc.validate(contract) is contract
    assert dict(mc.SETUP_PROGRESS.series) == {"self_reported_steps": "self_reported", "confirmed_completion": "confirmed"}


@pytest.mark.parametrize("change,message", [
    ({"unit": ""}, "missing unit"),
    ({"cohort": " "}, "missing cohort"),
    ({"version": 0}, "positive integer"),
    ({"domain": "vibes"}, "unknown domain"),
    ({"sources": ()}, "no source facts"),
    ({"sources": (mc.SourceFact("routes/x.py", "c", "f", "", "recorded"),)}, "incomplete source"),
    ({"sources": (mc.SourceFact("routes/x.py", "c", "f", "v1", "guessed"),)}, "unknown fact kind"),
    ({"series": ()}, "no result series"),
    ({"series": (("a", "confirmed"), ("a", "self_reported"))}, "declared twice"),
    ({"series": (("reads", "read"),)}, "no 'read' source"),
    ({"aggregation": "average_of_averages"}, "unknown aggregation"),
    ({"dedupe_key": ()}, "dedupe key"),
    ({"aggregation": "ratio", "numerator": "confirmed", "denominator": None}, "numerator and denominator"),
    ({"denominator": None}, "denominator and release evidence"),
    ({"release_evidence": ()}, "denominator and release evidence"),
    ({"missingness": "zero_fill"}, "never zero"),
    ({"domain": "wellness"}, "observational"),
    ({"domain": "wellness", "observational_only": True}, "comparison key"),
])
def test_incomplete_or_contradictory_contracts_are_refused(change, message):
    with pytest.raises(mc.ContractError, match=message):
        mc.validate(replace(mc.SETUP_PROGRESS, **change))


def test_observational_wellness_and_operational_contracts_are_accepted():
    mc.validate(replace(mc.SETUP_PROGRESS, id="wellness.example", domain="wellness", observational_only=True,
                        comparison_key=("discipline",), denominator=None, release_evidence=()))
    # R012 operational domains do not need a denominator unless they are ratios.
    mc.validate(replace(mc.SETUP_PROGRESS, id="horse.example", domain="horse", denominator=None, release_evidence=()))


def test_a_metric_id_registers_once():
    with pytest.raises(mc.ContractError, match="already registered"):
        mc.register(mc.SETUP_PROGRESS, mc.COMPUTE[mc.SETUP_PROGRESS.id])


def _result(**series):
    return {"metric": mc.SETUP_PROGRESS.id, "version": mc.SETUP_PROGRESS.version, **series}


@pytest.mark.parametrize("result,message", [
    (_result(self_reported_steps={}, confirmed_completion={"value": 1, "fact_kind": "self_reported"}), "declared 'confirmed'"),
    (_result(self_reported_steps={"barn": {"value": 2, "fact_kind": "confirmed"}},
             confirmed_completion={"value": 1, "fact_kind": "confirmed"}), "declared 'self_reported'"),
    (_result(self_reported_steps={}, confirmed_completion={"value": None}), "without saying why"),
    (_result(self_reported_steps={}), "lacks series 'confirmed_completion'"),
    ({**_result(self_reported_steps={}, confirmed_completion={"value": None, "missing": "no_telemetry"}), "version": 99},
     "another metric or version"),
])
def test_served_results_cannot_mix_fact_kinds_or_hide_missing_data(result, message):
    with pytest.raises(mc.ContractError, match=message):
        mc.conform(mc.SETUP_PROGRESS, result)


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_metric_contract_test_" + uuid.uuid4().hex]
            try:
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def member(db, user_id, role="barn_manager", barn_id="barn", status="active", **user):
    await db.users.update_one({"id": user_id}, {"$setOnInsert": {"id": user_id, "role": role, "barn_id": barn_id, **user}},
                              upsert=True)
    await db.account_memberships.insert_one({"user_id": user_id, "barn_id": barn_id, "role": role,
                                             "membership_status": status})


def progress(user_id, barn_id="barn", completed=False, **steps):
    return {"user_id": user_id, "barn_id": barn_id, "completed": completed, "completed_at": "2026-10-01T00:00:00+00:00" if completed else None,
            "steps": {step: steps.get(step, "pending") for step in STEPS}}


def test_no_progress_records_is_no_telemetry_not_zero(on_mongo):
    async def scenario(db):
        await member(db, "manager")
        await db.onboarding_progress.insert_one(progress("elsewhere", barn_id="other-barn", completed=True, barn="complete"))
        result = mc.conform(mc.SETUP_PROGRESS, await mc.barn_setup_progress(db, "barn", STEPS, as_of=AS_OF))
        assert result["setup_members"] == 1 and result["without_progress_record"] == 1
        assert result["accounts_with_progress"] == 0
        assert result["confirmed_completion"] == {"value": None, "missing": "no_telemetry"}
        assert all(v == {"value": None, "missing": "no_telemetry"} for v in result["self_reported_steps"].values())
        assert result["as_of"] == AS_OF.isoformat()
    on_mongo(scenario)


def test_self_reported_marks_and_confirmed_completion_are_separate_series(on_mongo):
    async def scenario(db):
        for uid in ("manager", "owner", "assistant"):
            await member(db, uid, role="barn_owner" if uid == "owner" else "barn_manager")
        await db.onboarding_progress.insert_many([
            # Marked every step complete but never passed the readiness check.
            progress("manager", barn="complete", locations="complete", review="complete"),
            progress("owner", completed=True, barn="complete", locations="skipped", review="complete"),
            progress("assistant", barn="in_progress", locations="unexpected"),
        ])
        result = mc.conform(mc.SETUP_PROGRESS, await mc.barn_setup_progress(db, "barn", STEPS, as_of=AS_OF))
        assert result["accounts_with_progress"] == 3
        assert result["confirmed_completion"] == {"value": 1, "of": 3, "fact_kind": "confirmed"}
        steps = result["self_reported_steps"]
        assert steps["barn"]["value"] == {"complete": 2, "in_progress": 1, "skipped": 0, "pending": 0, "other": 0}
        assert steps["locations"]["value"] == {"complete": 1, "in_progress": 0, "skipped": 1, "pending": 0, "other": 1}
        assert steps["review"]["value"]["complete"] == 2 and steps["review"]["of"] == 3
    on_mongo(scenario)


def test_only_current_single_barn_setup_members_are_counted(on_mongo):
    async def scenario(db):
        await member(db, "manager")
        await member(db, "groom", role="groom")                          # dashboard visitor, not setup
        await member(db, "ended", status="ended")                        # membership ended
        await member(db, "suspended", account_status="suspended")        # principal not current
        await member(db, "two-barns")                                    # also active elsewhere
        await db.account_memberships.insert_one({"user_id": "two-barns", "barn_id": "barn-b", "role": "barn_owner",
                                                 "membership_status": "active"})
        await member(db, "left-other")                                   # ended membership elsewhere still counts
        await db.account_memberships.insert_one({"user_id": "left-other", "barn_id": "barn-c", "role": "barn_owner",
                                                 "membership_status": "ended"})
        await db.onboarding_progress.insert_many([
            progress(uid, completed=True, barn="complete") for uid in ("manager", "groom", "ended", "suspended", "two-barns", "left-other")
        ] + [progress("manager", completed=True, barn="complete")])           # duplicated record: counted once
        result = mc.conform(mc.SETUP_PROGRESS, await mc.barn_setup_progress(db, "barn", STEPS, as_of=AS_OF))
        assert result["setup_members"] == 3                     # manager, two-barns, left-other
        assert result["unattributable_multi_barn"] == 2
        assert result["accounts_with_progress"] == 1 and result["without_progress_record"] == 0
        assert result["confirmed_completion"] == {"value": 1, "of": 1, "fact_kind": "confirmed"}
        assert result["self_reported_steps"]["barn"]["value"]["complete"] == 1
    on_mongo(scenario)


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _):
        return list(self.rows)


class _Collection:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def find(self, query, projection=None):
        self.queries.append(query)
        # The "active in another barn" lookup finds nothing in this fixture.
        return _Rows([] if isinstance(query.get("barn_id"), dict) else self.rows)


def _api(user):
    from routes.analytics import build_router
    db = {"account_memberships": _Collection([{"user_id": "m"}]),
          "users": _Collection([{"id": "m", "role": "barn_manager", "barn_id": "barn"}]),
          "onboarding_progress": _Collection([progress("m", completed=True, barn="complete")])}
    db_obj = type("Db", (), {"__getitem__": lambda self, k: db[k], "__getattr__": lambda self, k: db[k]})()
    app = FastAPI()
    app.include_router(build_router(db_obj, lambda: user, require_setup_role), prefix="/api")
    return TestClient(app), db


@pytest.mark.parametrize("path", ["/api/analytics/metrics", "/api/analytics/metrics/adoption.barn_setup_progress"])
def test_metrics_need_the_setup_role(path):
    groom, db = _api({"id": "g", "role": "groom", "barn_id": "barn"})
    assert groom.get(path).status_code == 403
    assert all(not c.queries for c in db.values())


def test_metric_route_serves_registered_ids_only_scoped_to_the_callers_barn(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    manager, db = _api({"id": "m", "role": "barn_manager", "barn_id": "barn"})
    assert manager.get("/api/analytics/metrics/adoption.unregistered").status_code == 404
    response = manager.get("/api/analytics/metrics/adoption.barn_setup_progress")
    assert response.status_code == 200, response.text
    assert db["account_memberships"].queries[0]["barn_id"] == "barn"
    assert db["onboarding_progress"].queries[0]["barn_id"] == "barn"
    assert response.json()["confirmed_completion"] == {"value": 1, "of": 1, "fact_kind": "confirmed"}
    listed = manager.get("/api/analytics/metrics").json()["metrics"]
    assert [m["id"] for m in listed] == [c.id for c in mc.listed()]  # dormant metrics are not listed
    assert listed[0]["denominator"] and listed[0]["missingness"] == "no_telemetry_is_null"
