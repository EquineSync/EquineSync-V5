"""Horse Passport transfer workflow tests.

The first transfer slice is intentionally owner-safe: it creates/accepts/cancels
TransferRequest rows, updates ownership on acceptance, and archives only the
selected safe categories.
"""
from __future__ import annotations

import os
import pathlib
import sys
import uuid
from datetime import datetime, timezone

import pytest
import requests
from dotenv import load_dotenv
from pymongo import MongoClient
from _signup_fixtures import signup_fields  # noqa: E402

sys.path.insert(0, "/app/backend")
load_dotenv("/app/backend/.env")


def _base_url() -> str:
    v = os.environ.get("REACT_APP_BACKEND_URL")
    if v:
        return v.rstrip("/")
    env = pathlib.Path(__file__).resolve().parents[2] / "frontend" / ".env"
    for line in env.read_text().splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            return line.split("=", 1)[1].strip().rstrip("/")
    raise RuntimeError("REACT_APP_BACKEND_URL not configured")


BASE = _base_url()
API = f"{BASE}/api"
TAG = "_htransfer_test"


@pytest.fixture
def db(_require_mongo):
    c = MongoClient(os.environ["MONGO_URL"])
    yield c[os.environ.get("DB_NAME") or "test_database"]
    c.close()


def _signup(role="horse_owner"):
    email = f"htransfer_{uuid.uuid4().hex[:10]}@example.com"
    r = requests.post(
        f"{API}/auth/signup",
        json={
            "email": email,
            "password": "securepass1",
            "full_name": "Horse Transfer Test",
            "role": role, **signup_fields(role),
        },
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def _bearer(session):
    return {"Authorization": f"Bearer {session['token']}"}


def _make_barn(db, prefix="barn_htransfer"):
    bid = f"{prefix}_{uuid.uuid4().hex[:10]}"
    db.barns.insert_one({"id": bid, "name": "Transfer Barn", "status": "active", TAG: True})
    return bid


def _put_user_in_barn(db, uid, bid, role):
    db.users.update_one({"id": uid}, {"$set": {"barn_id": bid, "role": role, TAG: True}})


def _owner(db, bid):
    s = _signup("horse_owner")
    _put_user_in_barn(db, s["user"]["id"], bid, "horse_owner")
    return s


def _manager(db, bid):
    s = _signup("horse_owner")
    _put_user_in_barn(db, s["user"]["id"], bid, "barn_manager")
    return s


def _make_horse(db, bid, owner_id):
    hid = f"horse_htransfer_{uuid.uuid4().hex[:10]}"
    db.horses.insert_one({
        "id": hid,
        "barn_id": bid,
        "name": "Transfer Horse",
        "breed": "Appendix",
        "color": "Bay",
        "discipline": "Hunter",
        "status": "active",
        "owner_id": owner_id,
        "primary_owner_id": owner_id,
        "secondary_owner_ids": [owner_id],
        "created_at": datetime.now(timezone.utc).isoformat(),
        TAG: True,
    })
    return hid


def _seed_sensitive_ledger_rows(db, bid, hid):
    db.horse_care_profiles.insert_one({
        "id": f"hcp_{uuid.uuid4().hex[:10]}",
        "horse_id": hid,
        "barn_id": bid,
        "feeding": {
            "grain_feed_type": "Balancer",
            "schedule": [{"time": "07:00", "label": "AM", "staff_note": "DO NOT TRANSFER"}],
            "supplements": [{"name": "Vitamin E", "dosage": "STAFF ONLY"}],
            "staff_only_warnings": "bites at feed door",
        },
        "turnout": {
            "schedule": [{"time": "09:00", "label": "north", "injury_risk_notes": "private"}],
            "turnout_group": "quiet",
        },
        "handling_behavior": {"notes": "private handling warning"},
        TAG: True,
    })
    db.horse_daily_check_logs.insert_one({
        "horse_id": hid,
        "barn_id": bid,
        "notes": "raw daily check must not transfer",
        TAG: True,
    })
    db.horse_ledger_alerts.insert_one({
        "horse_id": hid,
        "barn_id": bid,
        "trigger": "private alert trigger",
        "severity": "urgent",
        TAG: True,
    })
    db.horse_equipment.insert_one({
        "id": f"eq_{uuid.uuid4().hex[:10]}",
        "horse_id": hid,
        "barn_id": bid,
        "category": "saddle",
        "label": "Private saddle note",
        "status": "active",
        TAG: True,
    })
    db.horse_owner_visibility_policy.insert_one({
        "horse_id": hid,
        "barn_id": bid,
        "sections": {
            "feeding": {"allowlist": ["grain_feed_type"]},
            "turnout": {"allowlist": []},
            "equipment": {"allowlist": []},
        },
        TAG: True,
    })


def _cleanup(db):
    db.users.delete_many({TAG: True})
    db.barns.delete_many({TAG: True})
    db.horses.delete_many({TAG: True})
    for coll in (
        "horse_transfer_requests",
        "horse_transfer_archives",
        "horse_care_profiles",
        "horse_daily_check_logs",
        "horse_ledger_alerts",
        "horse_ledger_audit",
        "horse_equipment",
        "horse_owner_visibility_policy",
        "audit_log",
    ):
        db[coll].delete_many({TAG: True})
    db.horse_transfer_requests.delete_many({"horse_id": {"$regex": "^horse_htransfer_"}})
    db.horse_transfer_archives.delete_many({"horse_id": {"$regex": "^horse_htransfer_"}})
    db.audit_log.delete_many({
        "action": {"$regex": "^horse_transfer\\."},
        "metadata.horse_id": {"$regex": "^horse_htransfer_"},
    })


def _create_transfer(hid, new_owner, headers, **overrides):
    payload = {
        "horse_id": hid,
        "new_owner_user_id": new_owner["user"]["id"],
        "categories": ["identity_public", "ownership_record", "care_summary"],
    }
    payload.update(overrides)
    return requests.post(f"{API}/horse-transfers", headers=headers, json=payload, timeout=20)


def test_create_transfer_and_export_preview_are_owner_safe(db):
    bid = _make_barn(db)
    old_owner = _owner(db, bid)
    new_owner = _owner(db, bid)
    hid = _make_horse(db, bid, old_owner["user"]["id"])
    _seed_sensitive_ledger_rows(db, bid, hid)
    try:
        created = _create_transfer(hid, new_owner, _bearer(old_owner))
        assert created.status_code == 200, created.text
        assert created.json()["status"] == "pending_acceptance"
        tid = created.json()["id"]

        preview = requests.get(
            f"{API}/horse-transfers/{tid}/export-preview",
            headers=_bearer(old_owner),
            timeout=20,
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["policy_version"] == "horse-passport-transfer-v1"
        assert body["identity_public"]["name"] == "Transfer Horse"
        care = body["care_summary"]
        assert care["feeding"]["structured"] == {"grain_feed_type": "Balancer"}
        assert care["turnout"] is None
        assert care["equipment"] == []
        text = str(body)
        assert "DO NOT TRANSFER" not in text
        assert "STAFF ONLY" not in text
        assert "bites at feed door" not in text
        assert "private alert trigger" not in text
        assert "raw daily check must not transfer" not in text
        assert "staff_note" not in text
        assert "injury_risk_notes" not in text
        assert "Private saddle note" not in text
    finally:
        _cleanup(db)


def test_barn_manager_cannot_start_transfer_without_owner_approval(db):
    bid = _make_barn(db)
    old_owner = _owner(db, bid)
    new_owner = _owner(db, bid)
    manager = _manager(db, bid)
    hid = _make_horse(db, bid, old_owner["user"]["id"])
    try:
        r = _create_transfer(hid, new_owner, _bearer(manager))
        assert r.status_code == 403
        assert "current owner" in r.text
    finally:
        _cleanup(db)


def test_blocked_transfer_categories_are_rejected(db):
    bid = _make_barn(db)
    old_owner = _owner(db, bid)
    new_owner = _owner(db, bid)
    hid = _make_horse(db, bid, old_owner["user"]["id"])
    try:
        r = _create_transfer(
            hid,
            new_owner,
            _bearer(old_owner),
            categories=["identity_public", "messages"],
        )
        assert r.status_code == 422
        assert "blocked pending Product/Legal" in r.text
    finally:
        _cleanup(db)


def test_cancel_prevents_later_acceptance(db):
    bid = _make_barn(db)
    old_owner = _owner(db, bid)
    new_owner = _owner(db, bid)
    hid = _make_horse(db, bid, old_owner["user"]["id"])
    try:
        created = _create_transfer(hid, new_owner, _bearer(old_owner))
        assert created.status_code == 200, created.text
        tid = created.json()["id"]
        canceled = requests.post(
            f"{API}/horse-transfers/{tid}/cancel",
            headers=_bearer(old_owner),
            json={"reason": "sale changed"},
            timeout=20,
        )
        assert canceled.status_code == 200, canceled.text
        assert canceled.json()["status"] == "canceled"

        accepted = requests.post(
            f"{API}/horse-transfers/{tid}/accept",
            headers=_bearer(new_owner),
            json={},
            timeout=20,
        )
        assert accepted.status_code == 409
    finally:
        _cleanup(db)


def test_accept_updates_owner_and_cuts_off_prior_owner_summary_access(db):
    source_bid = _make_barn(db, "source_barn_htransfer")
    destination_bid = _make_barn(db, "dest_barn_htransfer")
    old_owner = _owner(db, source_bid)
    new_owner = _owner(db, destination_bid)
    hid = _make_horse(db, source_bid, old_owner["user"]["id"])
    _seed_sensitive_ledger_rows(db, source_bid, hid)
    db.horse_owner_visibility_policy.update_one(
        {"horse_id": hid},
        {"$set": {"sections.equipment.allowlist": ["category", "label"]}},
    )
    manager = _manager(db, source_bid)
    try:
        created = _create_transfer(
            hid,
            new_owner,
            _bearer(old_owner),
            destination_barn_id=destination_bid,
        )
        assert created.status_code == 200, created.text
        assert created.json()["status"] == "owner_approved"
        assert created.json()["requires_barn_approval"] is True
        tid = created.json()["id"]

        blocked_accept = requests.post(
            f"{API}/horse-transfers/{tid}/accept",
            headers=_bearer(new_owner),
            json={},
            timeout=20,
        )
        assert blocked_accept.status_code == 409
        assert "Barn approval is required" in blocked_accept.text

        barn_approved = requests.post(
            f"{API}/horse-transfers/{tid}/barn-approve",
            headers=_bearer(manager),
            json={"reason": "custody release approved"},
            timeout=20,
        )
        assert barn_approved.status_code == 200, barn_approved.text
        assert barn_approved.json()["status"] == "barn_approved"

        accepted = requests.post(
            f"{API}/horse-transfers/{tid}/accept",
            headers=_bearer(new_owner),
            json={},
            timeout=20,
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"

        horse = db.horses.find_one({"id": hid})
        assert horse["owner_id"] == new_owner["user"]["id"]
        assert horse["primary_owner_id"] == new_owner["user"]["id"]
        assert old_owner["user"]["id"] not in horse.get("secondary_owner_ids", [])
        assert horse.get("secondary_owner_ids") == []
        assert horse["barn_id"] == destination_bid
        equipment = db.horse_equipment.find_one({"horse_id": hid})
        assert equipment["barn_id"] == destination_bid

        old_read = requests.get(
            f"{API}/horse-ledger/{hid}/owner-summary",
            headers=_bearer(old_owner),
            timeout=20,
        )
        assert old_read.status_code == 404

        new_read = requests.get(
            f"{API}/horse-ledger/{hid}/owner-summary",
            headers=_bearer(new_owner),
            timeout=20,
        )
        assert new_read.status_code == 200, new_read.text
        assert new_read.json()["visible_sections"]["equipment"] == [
            {"category": "saddle", "label": "Private saddle note"}
        ]

        archive = db.horse_transfer_archives.find_one({"transfer_id": tid})
        assert archive is not None
        assert archive["snapshot"]["policy_version"] == "horse-passport-transfer-v1"
    finally:
        _cleanup(db)


def test_cross_barn_transfer_infers_destination_from_new_owner(db):
    source_bid = _make_barn(db, "source_barn_htransfer")
    destination_bid = _make_barn(db, "dest_barn_htransfer")
    old_owner = _owner(db, source_bid)
    new_owner = _owner(db, destination_bid)
    hid = _make_horse(db, source_bid, old_owner["user"]["id"])
    manager = _manager(db, source_bid)
    try:
        created = _create_transfer(hid, new_owner, _bearer(old_owner))
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["destination_barn_id"] == destination_bid
        assert body["requires_barn_approval"] is True
        tid = body["id"]

        approved = requests.post(
            f"{API}/horse-transfers/{tid}/barn-approve",
            headers=_bearer(manager),
            json={},
            timeout=20,
        )
        assert approved.status_code == 200, approved.text

        accepted = requests.post(
            f"{API}/horse-transfers/{tid}/accept",
            headers=_bearer(new_owner),
            json={},
            timeout=20,
        )
        assert accepted.status_code == 200, accepted.text
        horse = db.horses.find_one({"id": hid})
        assert horse["owner_id"] == new_owner["user"]["id"]
        assert horse["barn_id"] == destination_bid
    finally:
        _cleanup(db)


# HLC-07A1: callable-level, synthetic preview tests. These do not start the app
# or call the live HTTP fixtures above. The module's existing live allowlist
# classification remains unchanged; isolated execution must disable conftest.
class _PreviewCursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length=None):
        from copy import deepcopy
        return deepcopy(self.rows if length is None else self.rows[:length])


class _PreviewCollection:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def _rows(self, query):
        def matches(row):
            for key, value in query.items():
                if isinstance(value, dict) and "$ne" in value:
                    if row.get(key) == value["$ne"]:
                        return False
                elif row.get(key) != value:
                    return False
            return True
        self.store.reads.append(self.name)
        if self.store.failed_collection == self.name:
            raise RuntimeError("Synthetic source unavailable")
        return [row for row in self.store.rows.get(self.name, []) if matches(row)]

    async def find_one(self, query, projection=None):
        from copy import deepcopy
        rows = self._rows(query)
        return deepcopy(rows[0]) if rows else None

    def find(self, query, projection=None):
        return _PreviewCursor(self._rows(query))

    def __getattr__(self, operation):
        def unexpected(*args, **kwargs):
            self.store.writes.append((self.name, operation))
            raise AssertionError("Preview attempted an unexpected store operation")
        return unexpected


class _PreviewStore:
    def __init__(self):
        self.reads, self.writes = [], []
        self.failed_collection = None
        self.rows = {
            "horses": [{
                "id": "preview-horse", "barn_id": "source",
                "name": "Preview horse", "owner_id": "owner",
                "primary_owner_id": "owner", "secondary_owner_ids": ["co-owner"],
                "microchip": "PRIVATE-ID", "removed_custodian_user_ids": [],
            }],
            "horse_transfer_requests": [{
                "id": "preview-transfer", "horse_id": "preview-horse",
                "status": "pending_acceptance",
                "policy_version": "horse-passport-transfer-v1",
                "from_owner_user_id": "owner", "to_owner_user_id": "recipient",
                "created_by_user_id": "owner",
                "source_barn_id": "source", "destination_barn_id": "destination",
                "categories": ["identity_public", "ownership_record", "care_summary"],
            }],
            "horse_care_profiles": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "feeding": {
                    "grain_feed_type": "Balancer",
                    "staff_only_warnings": "PRIVATE-STAFF",
                    "schedule": [{"time": "07:00", "staff_note": "PRIVATE-SCHEDULE"}],
                },
                "handling_behavior": {"notes": "PRIVATE-HANDLING"},
            }],
            "horse_owner_visibility_policy": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "sections": {
                    "feeding": {"allowlist": ["grain_feed_type"]},
                    "turnout": {"allowlist": []}, "equipment": {"allowlist": []},
                },
            }],
            "horse_equipment": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "status": "active", "category": "saddle", "label": "PRIVATE-EQUIPMENT",
            }],
        }

    def __getitem__(self, name):
        return _PreviewCollection(self, name)

    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def preview_case(monkeypatch):
    import asyncio
    from copy import deepcopy
    from types import SimpleNamespace
    from fastapi.security import HTTPAuthorizationCredentials
    from starlette.requests import Request
    from routes import horse_transfers

    state = SimpleNamespace(
        db=_PreviewStore(), actor={"id": "owner", "role": "horse_owner", "barn_id": "source"},
        refresh_error=None, after_summary=None, summary_calls=0, auth_calls=0,
    )
    state.request = Request({"type": "http", "method": "GET", "path": "/api/horse-transfers/preview-transfer/export-preview", "headers": []})
    state.creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="synthetic-preview")
    real_summary = horse_transfers.build_owner_safe_transfer_care_summary

    async def summary(db, horse):
        state.summary_calls += 1
        result = await real_summary(db, horse)
        if state.after_summary:
            state.after_summary()
        return result

    async def current_user(*, creds, request):
        # The real authentication dependency owns session/membership policy.
        # This seam proves that its fresh result or refusal is used, not that
        # synthetic actors have passed real token or normal-login validation.
        assert creds is state.creds and request is state.request
        state.auth_calls += 1
        if state.refresh_error:
            raise state.refresh_error
        return deepcopy(state.actor)

    monkeypatch.setattr(horse_transfers, "build_owner_safe_transfer_care_summary", summary)
    router = horse_transfers.build_router(
        db=state.db, get_current_user=current_user, new_id=lambda: "unused"
    )
    endpoint = next(route.endpoint for route in router.routes if route.path == "/horse-transfers/{transfer_id}/export-preview")

    def preview():
        return asyncio.run(endpoint(
            "preview-transfer", state.request, deepcopy(state.actor), state.creds
        ))

    state.preview = preview
    state.horse = state.db.rows["horses"][0]
    state.transfer = state.db.rows["horse_transfer_requests"][0]
    yield state
    assert state.db.writes == []


@pytest.mark.parametrize("actor", [
    {"id": "owner", "role": "horse_owner", "barn_id": "source"},
    {"id": "co-owner", "role": "horse_owner", "barn_id": "source"},
    {"id": "manager", "role": "barn_manager", "barn_id": "source"},
    {"id": "admin", "role": "admin", "barn_id": "source"},
    {"id": "member-manager", "role": "barn_manager", "barn_id": "source",
     "home_role": "horse_owner", "home_barn_id": "elsewhere", "active_membership_id": "membership-source"},
])
def test_preview_current_authority_permitted_and_owner_safe(preview_case, actor):
    from copy import deepcopy
    case = preview_case
    case.actor = actor
    before = deepcopy(case.db.rows)
    first = case.preview()
    assert case.preview() == first
    assert case.auth_calls == case.summary_calls == 2
    assert first["policy_version"] == "horse-passport-transfer-v1"
    assert first["identity_public"]["id"] == "preview-horse"
    assert first["care_summary"]["feeding"]["structured"] == {"grain_feed_type": "Balancer"}
    assert first["care_summary"]["equipment"] == []
    assert "PRIVATE-" not in str(first)
    assert case.db.rows == before


@pytest.mark.parametrize("actor", [
    {"id": "recipient", "role": "horse_owner", "barn_id": "destination"},
    {"id": "recipient", "role": "horse_owner", "barn_id": "source"},
    {"id": "former-creator", "role": "horse_owner", "barn_id": "source"},
    {"id": "unrelated", "role": "horse_owner", "barn_id": "source"},
    {"id": "manager", "role": "barn_manager", "barn_id": "destination"},
    {"id": "owner", "role": "horse_owner", "barn_id": "destination"},
    {"id": "platform", "platform_role": "super_admin", "role": "horse_owner", "barn_id": "source"},
    {"id": "home-manager", "role": "horse_owner", "barn_id": "source",
     "home_role": "barn_manager", "home_barn_id": "elsewhere", "active_membership_id": "membership-source"},
])
def test_preview_current_authority_history_or_wrong_context_is_not_a_grant(preview_case, actor):
    from fastapi import HTTPException
    case = preview_case
    case.actor = actor
    case.transfer["created_by_user_id"] = "former-creator"
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert (error.value.status_code, error.value.detail) == (404, "Transfer request not found.")
    assert case.summary_calls == case.auth_calls == 0


@pytest.mark.parametrize("change", [
    ("transfer", "status", "accepted"),
    ("transfer", "status", "canceled"),
    ("transfer", "status", "unexpected"),
    ("transfer", "status", None),
    ("transfer", "horse_id", "missing"),
    ("transfer", "from_owner_user_id", "former-owner"),
    ("transfer", "source_barn_id", None),
    ("transfer", "policy_version", "unknown-policy"),
    ("transfer", "categories", ["care_summary", "messages"]),
    ("transfer", "categories", []),
    ("horse", "barn_id", "destination"),
    ("horse", "primary_owner_id", "new-owner"),
    ("horse", "removed_custodian_user_ids", ["owner"]),
])
def test_preview_current_authority_stale_or_ineligible_request_is_denied(preview_case, change):
    from fastapi import HTTPException
    case = preview_case
    target, key, value = change
    getattr(case, target)[key] = value
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 0


@pytest.mark.parametrize("status", ["owner_approved", "barn_approved", "pending_acceptance"])
def test_preview_current_authority_active_states_and_selected_categories(preview_case, status):
    case = preview_case
    case.transfer["status"] = status
    case.transfer["categories"] = ["identity_public"]
    result = case.preview()
    assert result["categories"] == ["identity_public"]
    assert "care_summary" not in result and "ownership_record" not in result
    assert case.summary_calls == 0 and case.auth_calls == 1


@pytest.mark.parametrize("change", [
    ("transfer", "status", "accepted"),
    ("transfer", "status", "canceled"),
    ("transfer", "horse_id", "missing"),
    ("transfer", "destination_barn_id", "changed-destination"),
    ("transfer", "to_owner_user_id", "changed-recipient"),
    ("transfer", "categories", ["identity_public"]),
    ("horse", "primary_owner_id", "new-owner"),
    ("horse", "barn_id", "destination"),
    ("horse", "secondary_owner_ids", []),
    ("horse", "removed_custodian_user_ids", ["owner"]),
    ("horse", "name", "New current name"),
    ("actor", "role", "staff"),
    ("actor", "barn_id", "destination"),
    ("actor", "home_barn_id", "changed-home"),
    ("actor", "active_membership_id", "changed-membership"),
    ("actor", "session_version", 1),
    ("actor", "account_status", "suspended"),
    ("actor", "role_status", "pending_review"),
    ("actor", "email_verified", False),
])
def test_preview_current_authority_change_during_projection_discards_snapshot(preview_case, change):
    from fastapi import HTTPException
    case = preview_case
    target, key, value = change
    case.after_summary = lambda: getattr(case, target).__setitem__(key, value)
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 1


@pytest.mark.parametrize("status", [401, 403])
def test_preview_current_authority_reauthentication_refusal_discards_snapshot(preview_case, status):
    from fastapi import HTTPException
    case = preview_case
    case.after_summary = lambda: setattr(case, "refresh_error", HTTPException(status, "Synthetic authentication refusal"))
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == status
    assert case.summary_calls == case.auth_calls == 1


@pytest.mark.parametrize("collection", [
    "horse_transfer_requests", "horses", "horse_care_profiles", "horse_owner_visibility_policy",
])
def test_preview_current_authority_unavailable_source_has_no_fallback_or_effect(preview_case, collection):
    case = preview_case
    case.db.failed_collection = collection
    with pytest.raises(RuntimeError, match="Synthetic source unavailable"):
        case.preview()
    case.db.failed_collection = None
    assert case.preview()["identity_public"]["id"] == "preview-horse"


@pytest.mark.parametrize("collection", ["horse_transfer_requests", "horses"])
def test_preview_current_authority_recheck_unavailable_discards_snapshot(preview_case, collection):
    case = preview_case
    case.after_summary = lambda: setattr(case.db, "failed_collection", collection)
    with pytest.raises(RuntimeError, match="Synthetic source unavailable"):
        case.preview()
    assert case.summary_calls == case.auth_calls == 1


def test_preview_current_authority_legacy_owner_and_removed_manager(preview_case):
    from fastapi import HTTPException
    case = preview_case
    case.horse.pop("primary_owner_id")
    assert case.preview()["identity_public"]["id"] == "preview-horse"
    case.actor = {"id": "removed-manager", "role": "barn_manager", "barn_id": "source"}
    case.horse["removed_custodian_user_ids"] = ["removed-manager"]
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 1
