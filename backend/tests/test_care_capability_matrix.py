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
                "routes.provider_care_reminders", "routes.sync_conflicts", "routes.ai_care_checklists",
                # Switched lanes: their writers count whenever they are mounted.
                "routes.care_preparations", "routes.care_help", "routes.specialist_incidents",
                "routes.care_task_corrections", "routes.care_recurrence",
                "routes.care_item_instructions", "routes.care_views", "routes.care_owner_requests",
                "routes.care_wellness_pulse", "routes.care_staff_notes", "routes.care_rehab_limits",
                "routes.care_document_review"}
CARE_OPERATION_PREFIXES = ("/api/incidents", "/api/safety-stops", "/api/lessons/{lesson_id}/safety-stop",
                           "/api/service-requests")
# Every editor-command adapter is either Care (its routes are matrix rows) or
# listed here with the group that owns it. A new adapter must pick a side.
NON_CARE_ADAPTERS = {
    "admin_facility_editor": "Admin portal", "admin_facility_status_editor": "Admin portal",
    "admin_support_editor": "Admin portal", "admin_user_action_editor": "Admin portal",
    "billing_revoke": "Finance", "finance_catalog": "Finance", "finance_recurring": "Finance",
    "financial_disclosure": "Finance", "financial_reconciliation": "Finance",
    "rider_financial_identity": "Finance", "trainer_financial_operations": "Finance",
    "trainer_package": "Finance", "trainer_package_refund": "Finance", "trainer_legacy_binding": "Finance",
    "care_editor_access_barn": "Identity", "care_editor_access_contact": "Identity",
    "care_editor_access_delegation": "Identity", "care_editor_access_guardian": "Identity",
    "care_editor_access_lease": "Identity", "care_editor_access_ledger": "Identity",
    "care_editor_access_report": "Identity", "care_editor_access_report_close": "Identity",
    "care_editor_access_sharing": "Identity", "care_editor_barn_create": "Identity",
    "care_editor_barn_join": "Identity", "care_editor_barn_join_review": "Identity",
    "workspace_invite": "Identity", "workspace_invite_action": "Identity", "workspace_module": "Identity",
    "care_editor_horse_move": "Horse lifecycle", "care_editor_horse_move_action": "Horse lifecycle",
    "care_editor_transfer": "Horse lifecycle", "care_editor_passport": "Horse lifecycle",
    "care_editor_correction": "Horse lifecycle", "care_editor_reconcile": "Horse lifecycle",
    "document_editor_reason": "Documents", "document_editor_request": "Documents",
    "document_editor_scan": "Documents", "document_editor_upload": "Documents",
    "paperwork_renewal": "Documents",
    "lesson_action": "Training", "lesson_completion": "Training", "training_action": "Training",
    "notification_barn_clock": "Communications", "notification_preferences": "Communications",
    "notification_sms_proof": "Communications",
    "provider_client_editor": "Provider", "provider_document_editor": "Provider",
    "provider_finance": "Provider", "provider_message_editor": "Provider",
    "service_decision_notice": "Provider", "service_decision_portal": "Provider",
}
# Writers inside Care modules that are not Care actions, with the reason.
OUT_OF_SCOPE = {
    ("POST", "/api/owners"): "Person record for an owner (Identity/Experience), not a care action",
    ("POST", "/api/riders"): "Rider record (Identity), not a care action",
    ("PUT", "/api/riders/{rider_id}/age"): "Rider record (Identity), not a care action",
    ("PUT", "/api/riders/{rider_id}/account"): "Rider record (Identity), not a care action",
    ("PUT", "/api/rider-profile-links/{rider_id}"): "Rider-to-student identity link and guardian notices (Facilities, #1751)",
    # FF-06-R008-A (HLC): corrects or marks a vet record or injury the barn already entered, keeping every earlier
    # version; mounted with the care routes, answering 404 unless HLC_FEATURES includes clinical_corrections.
    ("POST", "/api/vet-records/{record_id}/correction"): "Clinical correction (HLC, FF-06-R008), not a new care action",
    ("POST", "/api/vet-records/{record_id}/marking"): "Clinical marking (HLC, FF-06-R008), not a new care action",
    ("POST", "/api/injuries/{record_id}/correction"): "Clinical correction (HLC, FF-06-R008), not a new care action",
    ("POST", "/api/injuries/{record_id}/marking"): "Clinical marking (HLC, FF-06-R008), not a new care action",
}
FAMILIES_UNDER_R011 = ("FF-08", "FF-09", "FF-10", "FF-11")


def _is_withdraw(route):
    """An editor's withdraw closes the person's own action, which never arrived, and writes no Care record. Known by the
    route core/editor_commands.py registers, not by its path: another write under such a path is still a writer."""
    return route.endpoint.__module__ == "core.editor_commands" and route.name.startswith("editor_withdraw_")


def _mounted():
    import server
    out = {}
    for route in server.app.routes:
        if not isinstance(route, APIRoute) or _is_withdraw(route):
            continue
        for method in route.methods - {"HEAD"}:
            out[(method, route.path)] = route.endpoint.__module__
    return out


def _adapter(path):
    return path.split("/editor-commands/", 1)[1].split("/", 1)[0] if "/editor-commands/" in path else None


def _is_care_writer(method, path, module):
    if method == "GET":
        return False
    adapter = _adapter(path)
    if adapter is not None:
        return adapter not in NON_CARE_ADAPTERS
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
        for route in row.routes + row.switched_routes:
            assert route not in seen, f"{route} is in both {seen[route]} and {row.id}"
            seen[route] = row.id


def test_every_editor_adapter_is_assigned_to_care_or_another_group(mounted):
    adapters = {_adapter(path) for (method, path) in mounted if method != "GET" and _adapter(path)}
    care = {_adapter(path) for (_, path) in matrix.classified_routes() if _adapter(path)}
    assert not care & set(NON_CARE_ADAPTERS)
    assert adapters == care | set(NON_CARE_ADAPTERS), (
        f"Unassigned editor adapters: {sorted(adapters - care - set(NON_CARE_ADAPTERS))}; "
        f"stale: {sorted((care | set(NON_CARE_ADAPTERS)) - adapters)}")


def test_named_writer_collections_exist_in_source():
    import re
    source = "".join(path.read_text() for path in BACKEND.rglob("*.py")
                     if "tests" not in path.parts and "venv" not in str(path)
                     and path.name != "care_capability_matrix.py")
    for row in matrix.ACTIONS:
        for collection in row.writers:
            pattern = r"db\.%s\b|[\"']%s[\"']" % (collection, collection)
            assert re.search(pattern, source), f"{row.id} names {collection}, which no backend code uses"


SWITCHED = {"record_preparation": ("CARE_PREPARATION_ENABLED", "routes.care_preparations"),
            "staff_need_help": ("CARE_NEED_HELP_ENABLED", "routes.care_help"),
            "specialist_incident_reports": ("CARE_SPECIALIST_INCIDENTS_ENABLED", "routes.specialist_incidents"),
            "correct_task_outcome": ("CARE_TASK_OUTCOMES_ENABLED", "routes.care_task_corrections"),
            "preview_recurrence": ("CARE_RECURRENCE_ENABLED", "routes.care_recurrence"),
            "recommended_item_instructions": ("CARE_ITEM_INSTRUCTIONS_ENABLED", "routes.care_item_instructions"),
            "care_views": ("CARE_VIEWS_ENABLED", "routes.care_views"),
            "typed_owner_requests": ("CARE_OWNER_REQUESTS_ENABLED", "routes.care_owner_requests"),
            "owner_wellness_pulse": ("CARE_WELLNESS_PULSE_ENABLED", "routes.care_wellness_pulse"),
            "staff_notes": ("CARE_STAFF_NOTES_ENABLED", "routes.care_staff_notes"),
            "legacy_note_review": ("CARE_NOTES_REVIEW_ENABLED", "routes.care_note_review"),
            "rehab_limits": ("CARE_REHAB_LIMITS_ENABLED", "routes.care_rehab_limits"),
            "document_review": ("CARE_DOCUMENT_REVIEW_ENABLED", "routes.care_document_review")}


@pytest.mark.parametrize("row_id", sorted(SWITCHED))
def test_a_switched_lane_names_exactly_its_routers_routes(row_id):
    import importlib
    flag, module = SWITCHED[row_id]
    row = matrix.action(row_id)
    router = importlib.import_module(module).build_router(db=None, get_current_user=lambda: None)
    built = {(m, "/api" + r.path) for r in router.routes if isinstance(r, APIRoute) and not _is_withdraw(r)
             for m in r.methods - {"HEAD"}}
    assert set(row.switched_routes) == built
    # Off: held with its reason. On: current, and its routes are classified.
    assert matrix.state(row, {}) == matrix.HELD
    assert not set(row.switched_routes) & set(matrix.classified_routes({}))
    on = {flag: "true"}
    assert matrix.state(row, on) == matrix.CURRENT
    assert set(row.switched_routes) <= set(matrix.classified_routes(on))
    view = {r["id"]: r for r in matrix.operator_view(env=on)["actions"]}
    assert view[row_id]["state"] == "current" and "reason" not in view[row_id]
    assert view[row_id]["note"] == row.on_note and row.on_note  # what still limits it


def test_the_operator_view_reads_the_live_environment(monkeypatch):
    monkeypatch.setenv("CARE_NEED_HELP_ENABLED", "true")
    rows = {row["id"]: row for row in _client(MANAGER).get("/api/care/capability-matrix").json()["actions"]}
    assert rows["staff_need_help"]["state"] == "current"
    assert "barn manager turns it on" in rows["staff_need_help"]["note"]
    assert rows["record_preparation"]["state"] == "held"


def test_the_w1_row_is_current_only_when_switched_on_and_bound(monkeypatch):
    from core import care_instruction_versions as w1
    row = matrix.action("versioned_hay_instruction")
    router = __import__("core.care_w1_activation", fromlist=["x"]).build_router(db=None, get_current_user=lambda: None)
    built = {(m, "/api" + r.path) for r in router.routes if isinstance(r, APIRoute) for m in r.methods - {"HEAD"}}
    assert set(row.switched_routes) == built
    on = {"CARE_W1_ENABLED": "1"}
    monkeypatch.setattr(w1, "_W1_BINDINGS", ())
    assert matrix.state(row, on) == matrix.HELD  # switched on, nothing bound
    monkeypatch.setattr(w1, "_W1_BINDINGS", (object(),))
    assert matrix.state(row, on) == matrix.HELD  # bound, but new instructions are closed
    monkeypatch.setattr("core.care_w1_activation.CREATE_OPEN", True)
    assert matrix.state(row, on) == matrix.CURRENT and matrix.state(row, {}) == matrix.HELD


def test_named_switched_writers_exist_in_source():
    import re
    source = "".join(path.read_text() for path in BACKEND.rglob("*.py")
                     if "tests" not in path.parts and "venv" not in str(path)
                     and path.name != "care_capability_matrix.py")
    for row in matrix.ACTIONS:
        for collection in row.switched_writers:
            assert re.search(r"db\.%s\b|[\"']%s[\"']" % (collection, collection), source), (row.id, collection)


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
        if row.switch:
            assert row.state == matrix.HELD and "environment_switch" in row.prerequisites
            assert row.switched_routes and row.switched_authority
            # A lane names what it writes; only a lane of reads alone writes nothing.
            assert row.switched_writers or all(method == "GET" for method, _path in row.switched_routes), row.id
        else:
            assert not (row.switched_routes or row.switched_authority or row.switched_writers)


@pytest.mark.parametrize("family", FAMILIES_UNDER_R011)
def test_holding_a_lane_leaves_current_work_in_the_same_family(family):
    states = {row.state for row in matrix.ACTIONS if row.family == family}
    assert states == {matrix.CURRENT, matrix.HELD}


def test_held_lanes_have_no_reachable_route(mounted):
    paths = " ".join(path for _, path in mounted)
    for fragment in ("care-preparation", "care-assignment", "need-help", "care-help", "specialist-incident",
                     "biosecurity", "quarantine", "evacuation", "outcome-corrections",
                     "care-item-instructions", "care/views", "care-requests", "rehab-flags",
                     "stall-rest/restrictions", "documents/review-queue", "document_editor_review"):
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
    assert prep["prerequisites"] == [{"id": "environment_switch",
                                      "label": matrix.PREREQUISITES["environment_switch"].label,
                                      "owner": "Release"}]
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
