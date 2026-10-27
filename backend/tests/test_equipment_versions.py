"""FF-25-R010: equipment edits and archives name the version they read
(FACILITY_FEATURES=equipment_versions). Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_eqv"
ROOT = "/api/feature-modules/equipment"


def h(**extra):
    return {"Authorization": f"Bearer {create_token('mgr_eqv', 'barn_manager', BARN)}", "Content-Type": "application/json", **extra}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Versions Barn", "status": "active"})
    db.users.insert_one({"id": "mgr_eqv", "email": "mgr_eqv@example.test", "full_name": "Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.equipment_items.insert_one({"id": "eq1", "barn_id": BARN, "data": {"name": "Saddle", "condition": "good"},
                                   "created_at": "2026-10-01T00:00:00+00:00", "updated_at": "2026-10-01T00:00:00+00:00"})
    return db


def test_without_the_switch_writes_are_unchanged(client, db):
    assert client.patch(f"{ROOT}/records/eq1", headers=h(), json={"data": {"condition": "repair"}}).status_code == 200
    assert "record_version" not in client.get(ROOT, headers=h()).json()["records"][0]


def test_with_the_switch_writes_name_the_version_they_read(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_versions")
    version = client.get(ROOT, headers=h()).json()["records"][0]["record_version"]
    missing = client.patch(f"{ROOT}/records/eq1", headers=h(), json={"data": {"condition": "repair"}})
    assert missing.status_code == 428
    assert client.patch(f"{ROOT}/records/eq1", headers=h(**{"If-Match": version}), json={"data": {"condition": "repair"}}).status_code == 200
    stale = client.patch(f"{ROOT}/records/eq1", headers=h(**{"If-Match": version}), json={"data": {"condition": "retired"}})
    assert stale.status_code == 409
    current = stale.json()["detail"]["current"]
    assert current["data"]["condition"] == "repair" and current["record_version"] != version
    assert db.equipment_items.find_one({"id": "eq1"})["data"]["condition"] == "repair"
    assert client.delete(f"{ROOT}/records/eq1", headers=h()).status_code == 428
    assert client.delete(f"{ROOT}/records/eq1", headers=h(**{"If-Match": version})).status_code == 409
    assert client.delete(f"{ROOT}/records/eq1", headers=h(**{"If-Match": current["record_version"]})).status_code == 200


def test_other_modules_are_not_affected(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_versions")
    db.stall_assignments.insert_one({"id": "st1", "barn_id": BARN, "data": {"stall_id": "A1", "horse_name": "Comet"}})
    assert client.patch("/api/feature-modules/stall-map/records/st1", headers=h(), json={"data": {"row": 2}}).status_code == 200


def test_quoted_and_weak_etags_match_and_the_header_is_ignored_when_off(client, db, monkeypatch):
    stale = {"If-Match": '"not-the-version"'}
    assert client.patch(f"{ROOT}/records/eq1", headers=h(**stale), json={"data": {"notes": "off"}}).status_code == 200
    monkeypatch.setenv("FACILITY_FEATURES", "equipment_versions")
    version = client.get(ROOT, headers=h()).json()["records"][0]["record_version"]
    assert client.patch(f"{ROOT}/records/eq1", headers=h(**{"If-Match": f'W/"{version}"'}), json={"data": {"notes": "weak"}}).status_code == 200
    version = client.get(ROOT, headers=h()).json()["records"][0]["record_version"]
    assert client.patch(f"{ROOT}/records/eq1", headers=h(**{"If-Match": f'"{version}"'}), json={"data": {"notes": "quoted"}}).status_code == 200
