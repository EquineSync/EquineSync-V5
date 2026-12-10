"""Typed owner care requests (FF-11-R002), behind CARE_OWNER_REQUESTS_ENABLED.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_owner_requests as cor
from routes.care_owner_requests import build_router

from .test_community_help import ADMIN, GROOM, MANAGER, OWNER, PARENT, RIDER, TRAINER, _capture_audit, _seeded_db, _user

URL = "/api/horses/horse-2/care-requests"  # Bella, owned by owner-1


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    _capture_audit(monkeypatch)


def _db():
    db = _seeded_db()
    db.seed("invoice_quick_items", [
        {"id": "svc-clip", "barn_id": "barn-1", "description": "Body clip", "unit_amount": 85.0, "active": True},
        {"id": "svc-old", "barn_id": "barn-1", "description": "Retired", "unit_amount": 10.0, "active": False},
        {"id": "svc-b2", "barn_id": "barn-2", "description": "Elsewhere", "unit_amount": 5.0, "active": True},
        {"id": "svc-board", "barn_id": "barn-1", "description": "Full board", "unit_amount": 900.0, "active": True,
         "billing_kind": "recurring", "category": "board"},
        {"id": "svc-fly", "barn_id": "barn-1", "description": "Monthly fly spray", "unit_amount": 20.0, "active": True,
         "billing_kind": "recurring"},
        {"id": "svc-board-flipped", "barn_id": "barn-1", "description": "Pasture board", "unit_amount": 400.0,
         "active": True, "billing_kind": "per_occurrence", "category": "board"}])
    db.seed("horse_documents", [
        {"id": "doc-1", "horse_id": "horse-2", "barn_id": "barn-1", "uploaded_by_user_id": "owner-1",
         "status": "uploaded", "title": "Vet note"},
        {"id": "doc-other", "horse_id": "horse-2", "barn_id": "barn-1", "uploaded_by_user_id": "manager-1",
         "status": "uploaded", "title": "Barn file"},
        {"id": "doc-pending", "horse_id": "horse-2", "barn_id": "barn-1", "uploaded_by_user_id": "owner-1",
         "status": "upload_pending", "title": "Half uploaded"}])
    return db


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _post(db, user=OWNER, **body):
    body.setdefault("request_id", "req-000001")
    return _client(db, user).post(URL, json=body)


def test_a_temporary_care_change_needs_its_full_terms(on):
    db = _db()
    base = {"category": "care_change", "details": "Half ration while on box rest", "duration": "temporary"}
    assert _post(db, **base).status_code == 422  # no terms
    for missing in ("start_date", "end_date", "timezone", "afterward"):
        terms = {"start_date": "2026-11-10", "end_date": "2026-11-24", "timezone": "America/New_York",
                 "afterward": "review"}
        terms.pop(missing)
        assert _post(db, **base, temporary=terms).status_code == 422, missing
    bad = {"start_date": "2026-11-24", "end_date": "2026-11-10", "timezone": "America/New_York", "afterward": "review"}
    assert _post(db, **base, temporary=bad).status_code == 422
    bad_tz = {**bad, "start_date": "2026-11-10", "end_date": "2026-11-24", "timezone": "Mars/Base"}
    assert _post(db, **base, temporary=bad_tz).status_code == 422
    good = {"start_date": "2026-11-10", "end_date": "2026-11-24", "timezone": "America/New_York",
            "afterward": "return_to_current"}
    r = _post(db, **base, temporary=good)
    assert r.status_code == 200, r.text
    req = r.json()["request"]
    assert req["category"] == "care_change" and req["temporary"] == good and req["status"] == "submitted"
    assert db.written <= {cor.COLLECTION, "notifications"}  # no plan, task, booking or charge was touched


def test_each_kind_takes_only_its_own_terms(on):
    db = _db()
    assert _post(db, category="care_change", details="x", duration="ongoing",
                 temporary={"start_date": "2026-11-10"}).status_code == 422
    assert _post(db, category="visibility", details="x", service={"custom": "x"}).status_code == 422
    r = _post(db, category="visibility", details="x", visibility={"what": "Vet records", "with_whom": "Farrier"},
              service={"custom": "Clip"})  # a valid visibility request carrying a service's terms
    assert r.status_code == 422
    assert _post(db, category="ordering", details="x").status_code == 422
    assert _post(db, category="care_change", details="x", surprise=True).status_code == 422


def test_an_offered_service_shows_its_listed_price_and_a_custom_one_is_not_quoted(on):
    db = _db()
    offered = _post(db, category="service", details="Before the show", service={"catalog_item_id": "svc-clip"}).json()
    assert offered["request"]["service"] == {"kind": "offered", "catalog_item_id": "svc-clip", "description": "Body clip"}
    assert offered["request"]["price"]["state"] == "listed" and offered["request"]["price"]["amount"] == 85.0
    custom = _post(db, request_id="req-000002", category="service", details="Mane plait",
                   service={"custom": "Plait for Saturday"}).json()["request"]
    assert custom["price"]["state"] == "not_quoted" and "amount" not in custom["price"]
    for item in ("svc-old", "svc-b2", "nope"):
        r = _post(db, request_id=f"req-{item}xx", category="service", details="x", service={"catalog_item_id": item})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "care_request_unknown_service", item
    assert _post(db, request_id="req-000003", category="service", details="x",
                 service={"catalog_item_id": "svc-clip", "custom": "both"}).status_code == 422
    assert db.written <= {cor.COLLECTION, "notifications"}


def test_a_visibility_request_says_what_and_with_whom(on):
    db = _db()
    assert _post(db, category="visibility", details="x", visibility={"what": "Vet records"}).status_code == 422
    r = _post(db, category="visibility", details="For the sale", visibility={"what": "Vet records", "with_whom": "Buyer's vet"})
    assert r.json()["request"]["visibility"] == {"what": "Vet records", "with_whom": "Buyer's vet"}


def test_attachments_are_only_this_horses_documents_the_requester_uploaded(on):
    db = _db()
    ok = _post(db, category="care_change", details="See note", attachment_document_ids=["doc-1"])
    assert ok.json()["request"]["attachments"] == [{"document_id": "doc-1", "title": "Vet note"}]
    for ids in (["doc-other"], ["doc-pending"], ["missing"], ["doc-1"] * 6):
        r = _post(db, request_id=f"req-att-{len(ids)}{ids[0]}", category="care_change", details="x",
                  attachment_document_ids=ids)
        assert r.status_code == 422, ids


def test_only_the_owner_side_submits(on):
    db = _db()
    db.seed("horses", [{"id": "horse-g", "barn_id": "barn-1", "guardian_user_ids": ["parent-1"], "rider_id": "rider-1"}])
    for who in (MANAGER, TRAINER, GROOM, RIDER, _user("owner-9", "horse_owner")):
        assert _post(db, who, category="care_change", details="x").status_code == 403, who["id"]
    assert _post(db, OWNER, category="care_change", details="x").status_code == 200
    g = _client(db, PARENT).post("/api/horses/horse-g/care-requests",
                                 json={"request_id": "req-guard1", "category": "care_change", "details": "x"})
    assert g.status_code == 403  # a guardian named on the horse record alone is not a verified link (B7-5)
    r = _client(db, RIDER).post("/api/horses/horse-g/care-requests",
                                json={"request_id": "req-ride01", "category": "care_change", "details": "x"})
    assert r.status_code == 403  # the horse's rider is not its owner side
    other = _user("owner-b2", "horse_owner", barn_id="barn-2")
    assert _post(db, other, category="care_change", details="x").status_code == 404  # another barn's horse


def test_a_minor_owner_is_answered_for_by_their_verified_guardian(on, monkeypatch):
    db = _db()

    db.seed("student_profiles", [{"id": "sp-owner-1", "barn_id": "barn-1", "user_id": "owner-1"}])
    db.seed("guardian_links", [{"id": "gl-1", "student_profile_id": "sp-owner-1", "guardian_user_id": "parent-1",
                                "barn_id": "barn-1", "status": "active", "authority_scopes": ["COMMUNICATION"]}])

    async def resolve(db_, *, barn_id, user_ids):
        return ([{"user_id": "owner-1", "student_profile_id": "sp-owner-1", "guardian_user_ids": ["parent-1"]}]
                if "owner-1" in list(user_ids) else [])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert _post(db, OWNER, category="care_change", details="x").status_code == 403
    assert _post(db, PARENT, category="care_change", details="x").status_code == 200


def test_a_resend_is_a_replay_and_an_uncertain_save_can_be_checked(on):
    db = _db()
    c = _client(db, OWNER)
    receipt = "/api/horses/horse-2/care-requests/receipts/req-000001"
    assert c.get(receipt).json() == {"state": "unknown", "request": None}
    body = {"request_id": "req-000001", "category": "care_change", "details": "Extra hay"}
    first = c.post(URL, json=body).json()
    again = c.post(URL, json=body).json()
    assert again["replayed"] is True and again["request"]["id"] == first["request"]["id"]
    assert len(db[cor.COLLECTION].rows) == 1
    other = c.post(URL, json={**body, "details": "Less hay"})
    assert other.status_code == 409 and other.json()["detail"]["code"] == "care_request_id_reused"
    got = c.get(receipt).json()
    assert got["state"] == "recorded" and got["request"]["id"] == first["request"]["id"]
    assert _post(db, request_id="bad id!", category="care_change", details="x").status_code == 422


def test_reads_the_owner_sees_their_own_and_leads_see_all(on):
    db = _db()
    _post(db, OWNER, category="care_change", details="Owner ask")
    db.seed(cor.COLLECTION, [{"_id": "x", "id": "x", "barn_id": "barn-1", "horse_id": "horse-2", "category": "service",
                              "requested_by": {"user_id": "co-owner"}, "created_at": "2026-01-01"}])
    assert [i["details"] for i in _client(db, OWNER).get(URL).json()["items"]] == ["Owner ask"]
    assert len(_client(db, MANAGER).get(URL).json()["items"]) == 2
    assert _client(db, TRAINER).get(URL).status_code == 404  # not Bella's trainer (founder: only horses they train)
    next(h for h in db.horses.rows if h["id"] == "horse-2")["trainer_id"] = "trainer-1"
    assert len(_client(db, TRAINER).get(URL).json()["items"]) == 2
    assert _client(db, GROOM).get(URL).status_code == 404
    assert _client(db, _user("manager-b2", "barn_manager", barn_id="barn-2")).get(URL).status_code == 404



def test_a_removed_custodian_cannot_see_or_ask_about_the_horse(on):
    db = _db()
    _post(db, OWNER, category="visibility", details="Stop sharing",
          visibility={"what": "Everything", "with_whom": "Not the barn manager"})
    next(h for h in db.horses.rows if h["id"] == "horse-2")["removed_custodian_user_ids"] = ["manager-1", "trainer-1", "owner-1"]
    for who in (MANAGER, TRAINER):
        assert _client(db, who).get(URL).status_code == 404, who["id"]
    # FD-27: the list never fences an owner, so one left on it keeps their requests.
    assert _client(db, OWNER).get(URL).status_code == 200
    assert _post(db, OWNER, request_id="req-000009", category="care_change", details="x").status_code == 200
    assert _client(db, OWNER).get("/api/horses/horse-2/care-requests/receipts/req-000001").status_code == 200


def test_a_resend_stays_a_replay_after_the_service_is_retired(on):
    db = _db()
    body = {"category": "service", "details": "Before the show", "service": {"catalog_item_id": "svc-clip"}}
    first = _post(db, **body).json()
    next(r for r in db.invoice_quick_items.rows if r["id"] == "svc-clip")["active"] = False
    again = _post(db, **body)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["request"]["id"] == first["request"]["id"]


def test_a_request_id_is_per_horse(on):
    db = _db()
    db.seed("horses", [{"id": "horse-7", "barn_id": "barn-1", "owner_id": "owner-1", "name": "Pip"}])
    a = _post(db, category="care_change", details="x").json()["request"]["id"]
    b = _client(db, OWNER).post("/api/horses/horse-7/care-requests",
                                json={"request_id": "req-000001", "category": "care_change", "details": "y"})
    assert b.status_code == 200 and b.json()["request"]["id"] != a


def test_an_owner_sees_the_offered_services_with_listed_prices(on):
    db = _db()
    body = _client(db, OWNER).get("/api/horses/horse-2/care-requests/services").json()
    assert body["items"] == [{"catalog_item_id": "svc-clip", "description": "Body clip", "listed_amount": 85.0}]
    assert body["asking_as"] == "owner"   # the screen's gate: the same check as making a request
    assert _client(db, GROOM).get("/api/horses/horse-2/care-requests/services").status_code == 403
    assert _client(db, RIDER).get("/api/horses/horse-2/care-requests/services").status_code == 403



def test_monthly_items_are_not_requestable(on):
    db = _db()
    items = _client(db, OWNER).get("/api/horses/horse-2/care-requests/services").json()["items"]
    assert [i["catalog_item_id"] for i in items] == ["svc-clip"]  # board is managed by the barn, not requested
    for item in ("svc-board", "svc-fly", "svc-board-flipped"):  # recurring by kind, or a board level by category
        r = _post(db, request_id=f"req-{item}", category="service", details="x", service={"catalog_item_id": item})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "care_request_unknown_service", item


def test_a_manager_the_owner_removed_is_not_told_about_a_care_request(on):
    db = _db()
    next(h for h in db.horses.rows if h["id"] == "horse-2")["removed_custodian_user_ids"] = ["manager-1"]
    sent = _post(db, category="care_change", details="Half ration", duration="ongoing")
    assert sent.status_code < 300, sent.text
    told = {n["user_id"] for n in db.notifications.rows}
    assert ADMIN["id"] in told and "manager-1" not in told   # management is told; never the one the owner removed


def test_a_manager_on_the_removed_list_who_owns_the_horse_is_told_about_a_care_request(on):
    db = _db()
    horse = next(h for h in db.horses.rows if h["id"] == "horse-2")
    horse["removed_custodian_user_ids"] = ["manager-1"]
    horse["secondary_owner_ids"] = ["manager-1"]
    sent = _post(db, category="care_change", details="Half ration", duration="ongoing")
    assert sent.status_code < 300, sent.text
    assert "manager-1" in {n["user_id"] for n in db.notifications.rows}
