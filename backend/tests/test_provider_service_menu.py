"""FF-46-R002: a provider's offered-service menu and client service requests
(core/provider_service_menu.py), behind PROVIDER_FEATURES=service_menu.
Founder decision 27 Oct 2026, Part C. Real application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN = "psm-barn"
VET, VET2, OWNER, OUTSIDER, KID = "psm-vet", "psm-vet2", "psm-owner", "psm-outsider", "psm-kid"
ROLES = {VET: "veterinarian", VET2: "farrier", OWNER: "horse_owner", OUTSIDER: "horse_owner", KID: "horse_owner"}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_menu")


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Menu barn", "status": "active"})
    for uid, role in ROLES.items():
        extra = {"minor_status": "minor_13_to_17"} if uid == KID else {}
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([{"id": "psm-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "psm-h-kid", "barn_id": BARN, "name": "Pony", "owner_id": KID}])
    return db


SERVICE = {"name": "Dental float", "description": "Power float with sedation", "location_type": "barn_visit",
           "price_type": "fixed", "price": 180, "terms": "Sedation billed separately. 24h cancellation.",
           "agreement_link": "https://example.invalid/terms"}


def add(client, uid=VET, **over):
    return client.post("/api/service-provider/service-menu", headers=h(uid), json={**SERVICE, **over})


def ask(client, uid=OWNER, provider=VET, **over):
    body = {"horse_id": "psm-h1", "details": "Bella drops feed on the left"}
    body.update(over)
    return client.post(f"/api/provider-menus/{provider}/requests", headers=h(uid), json=body)


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.post("/api/service-provider/service-menu", headers=h(VET), json={"x": 1}).status_code == 404
    assert client.get(f"/api/provider-menus/{VET}", headers=h(OWNER)).status_code == 404
    assert client.get("/api/me/provider-service-requests", headers=h(OWNER)).status_code == 404


def test_a_service_records_what_the_founder_listed(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = add(client).json()
    assert row["seller_kind"] == "provider" and row["seller_id"] == VET
    assert (row["location_type"], row["price_type"], row["price_cents"]) == ("barn_visit", "fixed", 18000)
    assert row["terms"].startswith("Sedation") and row["terms_version"] == 1
    assert row["agreement_link"] == "https://example.invalid/terms"
    quote = add(client, name="Lameness workup", location_type="clinic", price_type="quote", price=None).json()
    assert quote["price_cents"] is None
    assert add(client, name="Shoeing", location_type="mobile", price_type="estimate", price=150).status_code == 201


@pytest.mark.parametrize("over", [
    {"location_type": "home"}, {"price_type": "free", "price": None}, {"price_type": "fixed", "price": None},
    {"price_type": "quote", "price": 50}, {"price": True}, {"price": -1}, {"name": " "},
    {"agreement_link": "javascript:alert(1)"}, {"terms": ""}, {"name": "x" * 121},
])
def test_what_a_service_refuses(client, isolated_app_database, enabled, over):
    db = seed(isolated_app_database)
    assert add(client, **over).status_code == 422
    assert db.provider_services.count_documents({}) == 0


def test_terms_are_versioned_and_earlier_versions_kept(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = add(client).json()["id"]
    url = f"/api/service-provider/service-menu/{sid}"
    same = client.put(url, headers=h(VET), json={"terms": SERVICE["terms"]}).json()
    assert same["terms_version"] == 1                                         # unchanged text: no new version
    changed = client.put(url, headers=h(VET), json={"terms": "48h cancellation now."}).json()
    assert changed["terms_version"] == 2 and changed["terms"] == "48h cancellation now."
    priced = client.put(url, headers=h(VET), json={"price_type": "estimate", "price": 200}).json()
    assert (priced["price_type"], priced["price_cents"], priced["terms_version"]) == ("estimate", 20000, 2)
    stored = db.provider_services.find_one({"id": sid})
    assert [t["version"] for t in stored["terms_versions"]] == [1, 2]
    assert client.put(url, headers=h(VET2), json={"name": "Mine now"}).status_code == 404


def test_a_client_sees_the_active_menu_and_the_custom_request(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    keep = add(client).json()["id"]
    gone = add(client, name="Old service").json()["id"]
    client.post(f"/api/service-provider/service-menu/{gone}/retire", headers=h(VET))
    out = client.get(f"/api/provider-menus/{VET}", headers=h(OWNER)).json()
    assert [s["id"] for s in out["services"]] == [keep]
    assert out["custom_request"]["available"] is True
    assert client.get(f"/api/provider-menus/{OWNER}", headers=h(OWNER)).status_code == 404   # not a provider


def test_a_request_keeps_what_was_offered_and_never_books_or_charges(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = add(client).json()["id"]
    r = ask(client, service_id=sid, operation_id="op-1")
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "submitted" and req["service"]["terms_version"] == 1
    assert req["service"]["price_cents"] == 18000 and req["horse_name"] == "Bella"
    assert ask(client, service_id=sid, operation_id="op-1").json()["id"] == req["id"]   # a retry, not a second
    change = {"price": 250, "price_type": "fixed", "terms": "New terms"}
    client.put(f"/api/service-provider/service-menu/{sid}", headers=h(VET), json=change)
    kept = client.get("/api/me/provider-service-requests", headers=h(OWNER)).json()["items"][0]
    assert kept["service"]["price_cents"] == 18000 and kept["service"]["terms"].startswith("Sedation")
    decided = client.post(f"/api/service-provider/service-requests/{req['id']}/decision", headers=h(VET),
                          json={"decision": "accept", "note": "Tuesday works"}).json()
    assert decided["status"] == "accepted"
    for name in ("provider_visits", "provider_invoices", "invoices", "payments", "bookings", "lesson_bookings"):
        assert db[name].count_documents({}) == 0, name
    assert db.audit_log.count_documents({"action": {"$regex": "^provider_service_menu\\.request_"}}) == 2


def test_the_custom_request_is_always_available(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    r = ask(client, custom_title="Second opinion on a sarcoid")
    assert r.status_code == 201 and r.json()["service"] is None and r.json()["custom_title"]
    assert ask(client, custom_title="No details", details=None).status_code == 422
    assert ask(client, details="no title").status_code == 422


@pytest.mark.parametrize("who,horse,status", [
    (OUTSIDER, "psm-h1", 404),      # not this horse's owner
    (KID, "psm-h-kid", 403),        # a minor's request goes through a guardian (not built)
    (VET2, "psm-h1", 403),          # a provider does not request here
])
def test_who_may_request(client, isolated_app_database, enabled, who, horse, status):
    db = seed(isolated_app_database)
    assert ask(client, uid=who, horse_id=horse, custom_title="x").status_code == status
    assert db.provider_service_requests.count_documents({}) == 0


def test_only_an_active_service_of_that_provider_can_be_requested(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    other = add(client, uid=VET2).json()["id"]
    assert ask(client, service_id=other).status_code == 404
    sid = add(client).json()["id"]
    client.post(f"/api/service-provider/service-menu/{sid}/retire", headers=h(VET))
    assert ask(client, service_id=sid).status_code == 404


def test_the_provider_reviews_and_the_client_may_withdraw(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = ask(client, custom_title="Help").json()["id"]
    decide = f"/api/service-provider/service-requests/{rid}/decision"
    assert client.post(decide, headers=h(VET2), json={"decision": "accept"}).status_code == 404   # not theirs
    assert client.post(decide, headers=h(OWNER), json={"decision": "accept"}).status_code == 403
    assert client.post(decide, headers=h(VET), json={"decision": "decline"}).status_code == 422  # give a reason
    assert client.post(decide, headers=h(VET), json={"decision": "maybe"}).status_code == 422
    out = client.post(decide, headers=h(VET), json={"decision": "decline", "note": "Outside my area"}).json()
    assert out["status"] == "declined"
    assert client.post(decide, headers=h(VET), json={"decision": "accept"}).status_code == 409
    rid2 = ask(client, custom_title="Again").json()["id"]
    withdraw = f"/api/me/provider-service-requests/{rid2}/withdraw"
    assert client.post(withdraw, headers=h(OUTSIDER)).status_code == 409
    assert client.post(withdraw, headers=h(OWNER)).json()["status"] == "withdrawn"
    assert client.post(f"/api/service-provider/service-requests/{rid2}/decision", headers=h(VET),
                       json={"decision": "accept"}).status_code == 409
    seen = client.get("/api/service-provider/service-requests", headers=h(VET), params={"status": "declined"})
    assert [r["id"] for r in seen.json()["items"]] == [rid]


def test_a_retired_service_is_not_edited_and_only_providers_keep_menus(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    sid = add(client).json()["id"]
    client.post(f"/api/service-provider/service-menu/{sid}/retire", headers=h(VET))
    assert client.put(f"/api/service-provider/service-menu/{sid}", headers=h(VET),
                      json={"name": "Back"}).status_code == 409
    assert add(client, uid=OWNER).status_code == 403
    assert client.get("/api/service-provider/service-menu", headers=h(OWNER)).status_code == 403


def test_a_replayed_id_for_another_request_is_refused(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    ask(client, custom_title="One", operation_id="op-x")
    assert ask(client, provider=VET2, custom_title="Two", operation_id="op-x").status_code == 409
