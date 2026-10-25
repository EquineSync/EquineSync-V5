"""Care source gaps and release boundaries (FF-08/09/10/11-R011).

FF-*-AC011: a held lane is unavailable with its reason shown to operators,
while ordinary authorized Care work stays usable. These tests hold the matrix
in core/care_capability_matrix.py to the mounted app: every Care writer is
classified exactly once, every classified route exists, and no held lane has
a mounted route.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_capability_matrix as matrix  # noqa: E402
from routes.care_capabilities import build_router  # noqa: E402

CARE_MODULES = {"routes.care", "routes.horse_ledger", "routes.horse_feed", "task_engine",
                "routes.care_lifecycle", "routes.community_help", "routes.owner_updates",
                "routes.provider_care_reminders"}
CARE_OPERATION_PREFIXES = ("/api/incidents", "/api/safety-stops", "/api/lessons/{lesson_id}/safety-stop")
# Editor adapters that share the care_editor_ prefix but belong to other groups.
NON_CARE_ADAPTERS = ("care_editor_access_", "care_editor_barn_", "care_editor_horse_move", "care_editor_transfer")
# Writers inside Care modules that are not Care actions, with the reason.
OUT_OF_SCOPE = {
    ("POST", "/api/owners"): "Person record for an owner (Identity/Experience), not a care action",
    ("POST", "/api/riders"): "Rider record (Identity), not a care action",
    ("PUT", "/api/riders/{rider_id}/age"): "Rider record (Identity), not a care action",
    ("PUT", "/api/riders/{rider_id}/account"): "Rider record (Identity), not a care action",
}
FAMILIES_UNDER_R011 = ("FF-08", "FF-09", "FF-10", "FF-11")


def _mounted():
    import server
    out = {}
    for route in server.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods - {"HEAD"}:
            out[(method, route.path)] = route.endpoint.__module__
    return out


def _is_care_writer(method, path, module):
    if method == "GET":
        return False
    if "/editor-commands/care_editor_" in path:
        adapter = path.split("/editor-commands/", 1)[1]
        return not adapter.startswith(NON_CARE_ADAPTERS)
    if module in CARE_MODULES:
        return True
    return path.startswith(CARE_OPERATION_PREFIXES)


@pytest.fixture(scope="module")
def mounted():
    return _mounted()


def test_every_care_writer_is_classified_once(mounted):
    classified = matrix.classified_routes()
    writers = {key for key, module in mounted.items() if _is_care_writer(*key, module)}
    unclassified = sorted(writers - set(classified) - set(OUT_OF_SCOPE))
    assert not unclassified, f"New Care writer(s) must be added to care_capability_matrix: {unclassified}"
    seen = {}
    for row in matrix.ACTIONS:
        for route in row.routes:
            assert route not in seen, f"{route} is in both {seen[route]} and {row.id}"
            seen[route] = row.id


def test_every_classified_route_is_mounted(mounted):
    stale = sorted(set(matrix.classified_routes()) - set(mounted))
    assert not stale, f"Matrix names routes that are not mounted: {stale}"
    assert not set(OUT_OF_SCOPE) - set(mounted)


def test_rows_are_complete_and_held_rows_have_no_routes():
    ids = [row.id for row in matrix.ACTIONS]
    assert len(ids) == len(set(ids))
    for row in matrix.ACTIONS:
        assert row.family in matrix.FAMILIES and row.requirements and row.label
        assert all(r.startswith(row.family + "-R") for r in row.requirements)
        if row.state == matrix.CURRENT:
            assert row.routes and row.authority and row.writers and not row.reason and not row.prerequisites
        else:
            assert row.state == matrix.HELD
            assert not row.routes and not row.writers
            assert row.reason and row.prerequisites
            assert all(p in matrix.PREREQUISITES for p in row.prerequisites)


@pytest.mark.parametrize("family", FAMILIES_UNDER_R011)
def test_holding_a_lane_leaves_current_work_in_the_same_family(family):
    states = {row.state for row in matrix.ACTIONS if row.family == family}
    assert states == {matrix.CURRENT, matrix.HELD}


def test_held_lanes_have_no_reachable_route(mounted):
    paths = " ".join(path for _, path in mounted)
    for fragment in ("care-preparation", "care-assignment", "need-help", "care-help", "specialist-incident",
                     "biosecurity", "quarantine", "evacuation"):
        assert fragment not in paths


# ---------------- operator view ----------------

def _client(user):
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


MANAGER = {"id": "m1", "role": "barn_manager", "barn_id": "barn-a"}
TRAINER = {"id": "t1", "role": "trainer", "barn_id": "barn-a"}
GROOM = {"id": "g1", "role": "groom", "barn_id": "barn-a"}
OWNER = {"id": "o1", "role": "horse_owner", "barn_id": "barn-a"}


@pytest.mark.parametrize("user", [MANAGER, TRAINER])
def test_operators_see_each_held_lane_with_its_reason(user):
    r = _client(user).get("/api/care/capability-matrix")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    rows = {row["id"]: row for row in r.json()["actions"]}
    prep = rows["record_preparation"]
    assert prep["state"] == "held" and "never counts as feeding" in prep["reason"]
    assert prep["prerequisites"] == [{"id": "preparation_contract",
                                      "label": matrix.PREREQUISITES["preparation_contract"].label,
                                      "owner": "Care"}]
    # A current lane reports only that it is available; it carries no reason,
    # route or writer detail, and it never claims more than its route allows.
    assert rows["task_outcome"] == {"id": "task_outcome", "family": "FF-09",
                                    "requirements": ["FF-09-R001", "FF-09-R003", "FF-09-R004"],
                                    "label": "Record a care task outcome", "state": "current"}


def test_family_filter_and_unknown_family():
    client = _client(MANAGER)
    body = client.get("/api/care/capability-matrix", params={"family": "FF-10"}).json()
    assert body["families"] == [{"id": "FF-10", "name": matrix.FAMILIES["FF-10"]}]
    assert {row["family"] for row in body["actions"]} == {"FF-10"}
    assert client.get("/api/care/capability-matrix", params={"family": "FF-99"}).status_code == 404


@pytest.mark.parametrize("user", [GROOM, OWNER])
def test_staff_and_owners_do_not_read_the_operator_view(user):
    assert _client(user).get("/api/care/capability-matrix").status_code == 403


def test_the_view_is_mounted_behind_the_facility_gate(mounted):
    import server
    route = next(r for r in server.app.routes
                 if isinstance(r, APIRoute) and r.path == "/api/care/capability-matrix")
    assert route.methods - {"HEAD"} == {"GET"}
    dependency_calls = {d.call for d in route.dependant.dependencies}
    assert dependency_calls & {d.dependency for d in server.PRODUCT_FACILITY_DEPS}
