"""TR-1: real backlog route, synthetic storage, no application startup.

The single import stub prevents core.audit from constructing the shared Mongo
client. Route authorization, relationship resolution, and projection stay real.
Run this file with --noconftest; the suite conftest starts the assembled app.
"""
from copy import deepcopy
from datetime import date, timedelta
import importlib
import sys
from types import ModuleType

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


PATH = "/api/owner-portal/training-performance"
MISSING = object()


class ForbiddenDatabase:
    def __getattr__(self, name):
        raise AssertionError(f"Global database access is forbidden: {name}")

    def __getitem__(self, name):
        raise AssertionError(f"Global database access is forbidden: {name}")


@pytest.fixture(scope="module")
def backlog():
    def owned_module(name):
        return name in {"core", "routes"} or name.startswith(("core.", "routes."))

    saved = {key: value for key, value in sys.modules.items() if owned_module(key)}
    package_attrs = {key: dict(vars(saved[key])) for key in ("core", "routes") if key in saved}
    startup_before = {key for key in ("server", "core.auth", "core.lifespan") if key in sys.modules}
    try:
        core = importlib.import_module("core")
        stub = ModuleType("core.db")
        stub.db = ForbiddenDatabase()
        sys.modules["core.db"] = stub
        core.db = stub
        module = importlib.import_module("routes.backlog")
        assert {key for key in ("server", "core.auth", "core.lifespan") if key in sys.modules} == startup_before
        yield module
    finally:
        # Imported modules can retain the stub in their globals. Remove only
        # newly loaded product modules and restore pre-existing package attrs.
        for key in list(sys.modules):
            if owned_module(key) and key not in saved:
                del sys.modules[key]
        sys.modules.update(saved)
        for key, attrs in package_attrs.items():
            package = saved[key]
            for attr in set(vars(package)) - set(attrs):
                delattr(package, attr)
            vars(package).update(attrs)


def value_at(row, key):
    value = row
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            return MISSING
        value = value[part]
    return value


def same_value(actual, expected):
    if isinstance(actual, list):
        return any(same_value(item, expected) for item in actual)
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    return actual is not MISSING and actual == expected


def matches(row, query):
    for key, expected in query.items():
        if key == "$or":
            if not any(matches(row, clause) for clause in expected):
                return False
            continue
        actual = value_at(row, key)
        if isinstance(expected, dict):
            for operator, operand in expected.items():
                if operator == "$exists":
                    if (actual is not MISSING) != operand:
                        return False
                elif operator == "$in":
                    if not any(same_value(actual, item) for item in operand):
                        return False
                else:
                    raise AssertionError(f"Unexpected query operator: {operator}")
        elif not same_value(actual, expected):
            return False
    return True


class Cursor:
    def __init__(self, rows, projection):
        self.rows = list(rows)
        self.projection = projection

    def sort(self, field, direction):
        self.rows.sort(key=lambda row: str(value_at(row, field)) if value_at(row, field) is not MISSING else "", reverse=direction == -1)
        return self

    async def to_list(self, limit):
        result = []
        for row in self.rows[:limit]:
            if self.projection == {"_id": 0}:
                result.append({key: deepcopy(value) for key, value in row.items() if key != "_id"})
            else:
                result.append({key: deepcopy(value_at(row, key)) for key, include in self.projection.items()
                               if include and value_at(row, key) is not MISSING})
        return result


class Collection:
    def __init__(self, rows=()):
        self.rows = deepcopy(list(rows))
        self.read_error = False

    def find(self, query, projection):
        if self.read_error:
            raise RuntimeError("Synthetic training read failure")
        return Cursor([row for row in self.rows if matches(row, query)], projection)

    def __getattr__(self, name):
        raise AssertionError(f"Unexpected collection operation: {name}")


class Database:
    def __init__(self):
        self.owners = Collection()
        self.horses = Collection([
            {"id": "H1", "barn_id": "B1", "owner_id": "O1", "guardian_user_ids": ["P1"]},
            {"id": "H2", "barn_id": "B1", "owner_id": "unrelated"},
            {"id": "H3", "barn_id": "B2", "owner_id": "O1", "guardian_user_ids": ["P1"]},
        ])
        self.training = Collection([training_row()])
        self.training_plans = Collection()
        self.show_entries = Collection()
        self.ride_gps_tracks = Collection()

    def __getattr__(self, name):
        raise AssertionError(f"Unexpected database collection: {name}")


def training_row(**changes):
    return {
        "id": "shared", "barn_id": "B1", "horse_id": "H1", "horse_name": "Synthetic H1",
        "trainer_id": "T1", "trainer_name": "Synthetic trainer", "date": "2026-10-19",
        "discipline": "Flatwork", "exercises": "Recorded transitions", "rating": 8,
        "homework": "Reviewed homework", "owner_shared_at": "2026-10-19T18:00:00Z", "owner_visible": True,
        "notes": "PRIVATE_NOTE", "cancel_reason": "PRIVATE_CANCEL_REASON",
        "guardian_guard_state_token": "PRIVATE_GUARD_STATE", "guardian_guard_scope_reference": "PRIVATE_GUARD_SCOPE",
        "guardian_guard_policy_version": "PRIVATE_GUARD_POLICY", "editor_proofs": ["PRIVATE_COMMAND"],
        "staff_metadata": "PRIVATE_STAFF", "unexpected_future_field": "PRIVATE_FUTURE", **changes,
    }


EXPECTED_PUBLIC = {
    "id": "shared", "horse_id": "H1", "horse_name": "Synthetic H1", "trainer_id": "T1",
    "trainer_name": "Synthetic trainer", "date": "2026-10-19", "discipline": "Flatwork",
    "exercises": "Recorded transitions", "rating": 8, "homework": "Reviewed homework",
    "shared_at": "2026-10-19T18:00:00Z",
}


@pytest.fixture
def endpoint(backlog, monkeypatch):
    clients = []

    # A parent reaches a horse as the verified guardian of its minor owner (founder B7-5: a guardian link that stands,
    # resolved by core.care_item_instructions and tested in test_parent_owner_access_links.py). This file is about
    # what the training projection shows, so that resolution is given here, read live from the fixture's horse rows
    # (their guardian_user_ids stand in for the verified link) so a relationship that ends is seen on the next read.
    async def guarded(db_, user, barn_id):
        return [h["id"] for h in db_.horses.rows
                if h.get("barn_id") == barn_id and user.get("id") in (h.get("guardian_user_ids") or [])]
    monkeypatch.setattr("core.care_item_instructions.guardian_horse_ids", guarded)

    def make(role="horse_owner", *, db=None):
        db = db or Database()
        actor = {"id": "P1" if role == "parent" else "O1", "role": role, "barn_id": "B1"}

        async def current_user():
            return dict(actor)

        def no_new_id():
            raise AssertionError("Read route must not generate operational identities")

        app = FastAPI()
        app.include_router(backlog.build_router(db=db, get_current_user=current_user, new_id=no_new_id), prefix="/api")
        # No context-manager entry: do not run even a test-app lifespan.
        client = TestClient(app, raise_server_exceptions=False)
        clients.append(client)
        return client, db, actor

    yield make
    for client in clients:
        client.close()


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_only_explicitly_shared_current_horse_rows_use_exact_public_dto(endpoint, role):
    client, db, _ = endpoint(role)
    rows = [training_row(id=f"private-{value!r}", owner_visible=value, date="2099-01-01")
            for value in (False, None, "true", 1)]
    missing = training_row(id="missing", visibility="owner_visible")
    del missing["owner_visible"]
    rows.extend([missing, training_row(id="unrelated", horse_id="H2"), training_row(id="foreign", barn_id="B2", horse_id="H3")])
    db.training.rows.extend(rows)
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.json()["ride_logs"] == [EXPECTED_PUBLIC]
    assert "PRIVATE_" not in response.text


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
@pytest.mark.parametrize("flag", [[True], [False, True]])
def test_array_publication_flag_is_rejected_at_final_projection(endpoint, role, flag):
    client, db, _ = endpoint(role)
    malformed = training_row(id="array-flag", owner_visible=flag, date="2099-01-01")
    # Mongo scalar equality can match an array containing True. Keep that query
    # behavior in the fixture so the response boundary must reject the row.
    assert matches(malformed, {"owner_visible": True})
    db.training.rows.append(malformed)
    before = deepcopy(db.training.rows)
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.json()["ride_logs"] == [EXPECTED_PUBLIC]
    assert "PRIVATE_" not in response.text
    assert db.training.rows == before


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
@pytest.mark.parametrize("cancellation", [{"cancelled": True}, {"status": "cancelled"}])
@pytest.mark.parametrize("stamp", ["2026-10-20T10:00:00Z", "", None])
def test_cancelled_shared_history_retains_facts_without_completion_or_reason(endpoint, role, cancellation, stamp):
    client, db, _ = endpoint(role)
    db.training.rows = [training_row(**cancellation, cancelled_at=stamp), training_row(id="private-cancel", owner_visible=False, cancelled=True)]
    response = client.get(PATH)
    assert response.status_code == 200
    expected = {**EXPECTED_PUBLIC, "cancelled": True}
    if stamp:
        expected["cancelled_at"] = stamp
    assert response.json()["ride_logs"] == [expected]
    assert "PRIVATE_" not in response.text
    assert "completed" not in response.json()["ride_logs"][0]


@pytest.mark.parametrize("role", ["admin", "barn_manager", "trainer"])
def test_staff_raw_response_remains_barn_scoped(endpoint, role):
    client, db, _ = endpoint(role)
    private = training_row(id="staff-private", owner_visible=False, horse_id="H2", date="2026-10-20")
    malformed = training_row(id="staff-array", owner_visible=[False, True], date="2026-10-21")
    db.training.rows.extend([private, malformed, training_row(id="foreign", barn_id="B2")])
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.json()["ride_logs"] == [malformed, private, training_row()]


@pytest.mark.parametrize("role", ["rider", "groom", "working_student", "veterinarian", "barn_owner"])
def test_existing_denied_roles_remain_denied(endpoint, role):
    client, _, _ = endpoint(role)
    response = client.get(PATH)
    assert response.status_code == 403
    assert response.json() == {"detail": "Permission denied"}


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_current_relationship_is_resolved_on_every_read(endpoint, role):
    client, db, _ = endpoint(role)
    assert client.get(PATH).json()["ride_logs"] == [EXPECTED_PUBLIC]
    db.horses.rows[0] = {"id": "H1", "barn_id": "B1", "owner_id": "unrelated"}
    # The still-linked B2 horse must not rescue access in B1.
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.json() == {"plans": [], "shows": [], "rides": [], "ride_logs": []}


def test_linked_owner_record_uses_real_relationship_helper(endpoint):
    client, db, _ = endpoint()
    db.horses.rows[0]["owner_id"] = "owner-record"
    db.owners.rows = [{"id": "owner-record", "barn_id": "B1", "linked_user_id": "O1"}]
    assert client.get(PATH).json()["ride_logs"] == [EXPECTED_PUBLIC]
    db.owners.rows[0]["barn_id"] = "B2"
    assert client.get(PATH).json()["ride_logs"] == []


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_withdrawal_repeat_reads_and_role_change_have_no_effects(endpoint, role):
    client, db, actor = endpoint(role)
    before = {name: deepcopy(collection.rows) for name, collection in vars(db).items()}
    first = client.get(PATH)
    assert first.status_code == 200
    assert client.get(PATH).json() == first.json()
    for name, collection in vars(db).items():
        assert collection.rows == before[name]
    db.training.rows[0]["owner_visible"] = False
    assert client.get(PATH).json()["ride_logs"] == []
    actor["role"] = "rider"
    assert client.get(PATH).status_code == 403
    assert db.training.rows[0]["owner_visible"] is False


def test_owned_horse_with_no_training_has_empty_logs(endpoint):
    client, db, _ = endpoint()
    db.training.rows = []
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.json()["ride_logs"] == []


def test_filtering_precedes_descending_sort_and_100_row_limit(endpoint):
    client, db, _ = endpoint()
    db.training.rows = [training_row(id=f"shared-{i:03}", date=(date(2026, 1, 1) + timedelta(days=i)).isoformat()) for i in range(105)]
    db.training.rows.extend(training_row(id=f"hidden-{i}", owner_visible=False, date="9999-01-01") for i in range(110))
    response = client.get(PATH)
    assert response.status_code == 200
    rows = response.json()["ride_logs"]
    assert [row["id"] for row in rows] == [f"shared-{i:03}" for i in range(104, 4, -1)]
    assert all(set(row) == set(EXPECTED_PUBLIC) for row in rows)


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_other_response_sections_are_preserved(endpoint, role):
    client, db, _ = endpoint(role)
    plan = {"id": "plan", "barn_id": "B1", "data": {"horse_id": "H1", "goal": "existing-plan"}, "updated_at": "2026-10-19"}
    show = {"id": "show", "barn_id": "B1", "data": {"horse_id": "H1", "start_date": "2026-10-19", "results": "existing-show"}}
    ride = {"id": "ride", "barn_id": "B1", "data": {"horse_id": "H1", "started_at": "2026-10-19", "track_url": "existing-ride"}}
    db.training_plans.rows = [plan]
    db.show_entries.rows = [show]
    db.ride_gps_tracks.rows = [ride]
    response = client.get(PATH)
    assert response.status_code == 200
    owner_plan = {"id": "plan", "horse_id": "H1", "horse_name": None, "trainer_id": None, "trainer_name": None,
                  "goal": "existing-plan", "status": "planned", "updated_at": "2026-10-19"}
    owner_show = {"id": "show", "horse_id": "H1", "horse_name": None, "rider_name": None, "show_name": None,
                  "start_date": "2026-10-19", "entry_status": None, "results": "existing-show", "updated_at": None}
    owner_ride = {"id": "ride", "horse_id": "H1", "horse_name": None, "rider_name": None, "started_at": "2026-10-19",
                  "distance_miles": None, "duration_minutes": None}
    assert response.json() == {"plans": [owner_plan], "shows": [owner_show], "rides": [owner_ride], "ride_logs": [EXPECTED_PUBLIC]}


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_plan_notes_and_staff_metadata_never_reach_owners(endpoint, role):
    client, db, _ = endpoint(role)
    db.training_plans.rows = [{"id": "plan", "barn_id": "B1", "created_by": "STAFF_ID", "updated_by": "STAFF_ID",
                               "data": {"horse_id": "H1", "horse_name": "Synthetic H1", "trainer_user_id": "T1", "goal": "Lengthen stride",
                                        "status": "active", "plan_notes": "PRIVATE_PLAN_NOTES", "target_date": "2026-12-01"},
                               "updated_at": "2026-10-19"}]
    plans = client.get(PATH).json()["plans"]
    assert plans == [{"id": "plan", "horse_id": "H1", "horse_name": "Synthetic H1", "trainer_id": "T1", "trainer_name": None,
                      "goal": "Lengthen stride", "status": "active", "updated_at": "2026-10-19"}]
    assert "PRIVATE_PLAN_NOTES" not in str(plans) and "STAFF_ID" not in str(plans)


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_failed_training_read_never_returns_success_or_unfiltered_fallback(endpoint, role):
    client, db, _ = endpoint(role)
    db.training.read_error = True
    response = client.get(PATH)
    assert response.status_code == 500
    assert "PRIVATE_" not in response.text
    assert "Synthetic training read failure" not in response.text


@pytest.mark.parametrize("role", ["admin", "barn_manager", "trainer"])
def test_staff_still_read_whole_plans(endpoint, role):
    client, db, _ = endpoint(role)
    plan = {"id": "plan", "barn_id": "B1", "created_by": "STAFF_ID",
            "data": {"horse_id": "H1", "goal": "g", "plan_notes": "STAFF_NOTES"}, "updated_at": "2026-10-19"}
    db.training_plans.rows = [plan]
    assert client.get(PATH).json()["plans"] == [plan]


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_no_gps_or_staff_metadata_reaches_owners_in_shows_or_rides(endpoint, role):
    client, db, _ = endpoint(role)
    db.show_entries.rows = [{"id": "show", "barn_id": "B1", "created_by": "STAFF_ID", "updated_by": "STAFF_ID",
                             "data": {"horse_id": "H1", "show_name": "County", "start_date": "2026-10-19", "venue_lat": 41.9,
                                      "entry_status": "submitted", "results": "2nd", "private_staff_note": "PRIVATE"}}]
    db.ride_gps_tracks.rows = [{"id": "ride", "barn_id": "B1", "created_by": "STAFF_ID",
                                "data": {"horse_id": "H1", "started_at": "2026-10-19", "distance_miles": 4.2, "duration_minutes": 50,
                                         "track_url": "https://maps.example/track/abc", "coordinates": [[41.9, -87.6]],
                                         "route_geojson": {"type": "LineString"}}}]
    body = client.get(PATH).json()
    assert body["shows"] == [{"id": "show", "horse_id": "H1", "horse_name": None, "rider_name": None, "show_name": "County",
                              "start_date": "2026-10-19", "entry_status": "submitted", "results": "2nd", "updated_at": None}]
    assert body["rides"] == [{"id": "ride", "horse_id": "H1", "horse_name": None, "rider_name": None, "started_at": "2026-10-19",
                              "distance_miles": 4.2, "duration_minutes": 50}]
    text = str(body["shows"]) + str(body["rides"])
    for secret in ("track", "coordinates", "geojson", "41.9", "STAFF_ID", "PRIVATE", "venue_lat"):
        assert secret not in text


@pytest.mark.parametrize("role", ["admin", "barn_manager", "trainer"])
def test_staff_still_read_whole_shows_and_rides(endpoint, role):
    client, db, _ = endpoint(role)
    ride = {"id": "ride", "barn_id": "B1", "data": {"horse_id": "H1", "started_at": "2026-10-19", "track_url": "kept-for-staff"}}
    show = {"id": "show", "barn_id": "B1", "created_by": "STAFF_ID", "data": {"horse_id": "H1", "start_date": "2026-10-19", "x": 1}}
    db.ride_gps_tracks.rows = [ride]
    db.show_entries.rows = [show]
    body = client.get(PATH).json()
    assert body["rides"] == [ride] and body["shows"] == [show]


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_a_structured_value_in_an_allowlisted_field_never_crosses(endpoint, role):
    client, db, _ = endpoint(role)
    ride_data = {"horse_id": "H1", "started_at": "2026-10-19", "distance_miles": {"route": [[41.9, -87.6]]}}
    db.ride_gps_tracks.rows = [{"id": "ride", "barn_id": "B1", "data": ride_data}]
    db.show_entries.rows = [{"id": "show", "barn_id": "B1", "data": {"horse_id": "H1", "results": {"route": [[41.9, -87.6]]}}}]
    body = client.get(PATH).json()
    assert body["rides"][0]["distance_miles"] is None and body["shows"][0]["results"] is None and "41.9" not in str(body)


@pytest.mark.parametrize("flag", [True, "true", 1, [True], None])
def test_plan_notes_cross_only_on_an_exact_true(endpoint, flag):
    client, db, _ = endpoint("horse_owner")
    row = {"id": "plan", "barn_id": "B1", "data": {"horse_id": "H1", "goal": "g", "plan_notes": "SHARED_NOTES"}, "updated_at": "2026-10-19"}
    if flag is not None:
        row["notes_owner_visible"] = flag
    db.training_plans.rows = [row]
    plans = client.get(PATH).json()["plans"]
    assert ("SHARED_NOTES" in str(plans)) is (flag is True)
