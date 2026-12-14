"""FF-10-R010: Health Care Logs status changes and archives name the version they read
(CARE_RECORD_VERSIONS_ENABLED), so a change someone else saved in between is not overwritten.
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_crv"
ENV = "CARE_RECORD_VERSIONS_ENABLED"

# module key -> (collection, starting data, someone else's change, the screen's change)
STORES = {
    "farrier-history": ("farrier_history",
                        {"horse_name": "Comet", "farrier_name": "Sam", "status": "scheduled"},
                        {"notes": "Pulled a front shoe"}, {"status": "complete"}),
    "medication-logs": ("medication_administration_logs",
                        {"horse_name": "Comet", "medication_name": "Bute", "dosage": "1 g", "status": "scheduled"},
                        {"dosage": "2 g"}, {"notes": "Given with feed"}),
    "injury-tracking": ("injury_lameness_cases",
                        {"horse_name": "Comet", "case_title": "Left fore heat", "status": "open"},
                        {"severity": "moderate"}, {"status": "resolved"}),
}


def h(**extra):
    return {"Authorization": f"Bearer {create_token('mgr_crv', 'barn_manager', BARN)}",
            "Content-Type": "application/json", **extra}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Care Versions Barn", "status": "active"})
    db.users.insert_one({"id": "mgr_crv", "email": "mgr_crv@example.test", "full_name": "Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    for key, (collection, data, _other, _mine) in STORES.items():
        db[collection].insert_one({"id": f"rec-{key}", "barn_id": BARN, "data": dict(data),
                                   "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00"})
    return db


def _listed(client, key):
    return client.get(f"/api/feature-modules/{key}", headers=h()).json()["records"][0]


@pytest.mark.parametrize("key", sorted(STORES))
def test_without_the_switch_writes_are_unchanged(client, db, monkeypatch, key):
    monkeypatch.delenv(ENV, raising=False)
    collection, _data, _other, mine = STORES[key]
    assert "record_version" not in _listed(client, key)
    assert client.patch(f"/api/feature-modules/{key}/records/rec-{key}", headers=h(),
                        json={"data": mine}).status_code == 200
    assert client.delete(f"/api/feature-modules/{key}/records/rec-{key}", headers=h()).status_code == 200
    assert db[collection].find_one({"id": f"rec-{key}"})["archived_at"]


@pytest.mark.parametrize("key", sorted(STORES))
def test_with_the_switch_a_change_saved_in_between_is_shown_not_overwritten(client, db, monkeypatch, key):
    monkeypatch.setenv(ENV, "true")
    collection, _data, other, mine = STORES[key]
    url = f"/api/feature-modules/{key}/records/rec-{key}"
    seen = _listed(client, key)["record_version"]
    assert client.patch(url, headers=h(), json={"data": mine}).status_code == 428
    # Someone else saves first, from the same version.
    assert client.patch(url, headers=h(**{"If-Match": seen}), json={"data": other}).status_code == 200
    stale = client.patch(url, headers=h(**{"If-Match": seen}), json={"data": mine})
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "record_changed"
    current = detail["current"]
    for field, value in other.items():
        assert current["data"][field] == value
    assert current["record_version"] != seen
    stored = db[collection].find_one({"id": f"rec-{key}"})["data"]
    assert all(stored.get(field) != value for field, value in mine.items())
    # From the version it now shows, the person's change goes through.
    assert client.patch(url, headers=h(**{"If-Match": current["record_version"]}), json={"data": mine}).status_code == 200
    latest = _listed(client, key)["record_version"]
    assert client.delete(url, headers=h()).status_code == 428
    assert client.delete(url, headers=h(**{"If-Match": seen})).status_code == 409
    assert client.delete(url, headers=h(**{"If-Match": f'"{latest}"'})).status_code == 200
    assert db[collection].find_one({"id": f"rec-{key}"})["archived_at"]


def test_the_care_switch_leaves_other_modules_alone(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    db.equipment_items.insert_one({"id": "eq1", "barn_id": BARN, "data": {"name": "Saddle", "condition": "good"},
                                   "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00"})
    assert client.patch("/api/feature-modules/equipment/records/eq1", headers=h(),
                        json={"data": {"condition": "repair"}}).status_code == 200
    assert "record_version" not in client.get("/api/feature-modules/equipment", headers=h()).json()["records"][0]


@pytest.mark.parametrize("value,on", [("1", True), ("on", True), (" YES ", True), ("false", False), ("", False)])
def test_switch_values(monkeypatch, value, on):
    from routes import backlog
    monkeypatch.setenv(ENV, value)
    assert backlog._care_record_versions_on() is on
    assert backlog._versions_required("medication-logs") is on


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_stale_health_write_requires_current_reach_before_returning_record(client, db, monkeypatch, method):
    from core import module_reach

    monkeypatch.setenv(ENV, "true")

    async def refused(*args, **kwargs):
        raise module_reach.ReachRefused("Permission denied")

    monkeypatch.setattr(module_reach, "require_reach", refused)
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    body = {"data": {"status": "complete"}} if method == "PATCH" else None
    answer = client.request(method, url, headers=h(**{"If-Match": "outdated"}), json=body)
    assert answer.status_code == 403
    assert answer.json() == {"detail": "Permission denied"}
    row = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert row["data"]["status"] == "scheduled" and "archived_at" not in row
