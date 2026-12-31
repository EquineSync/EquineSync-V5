"""FF-46-R002: a provider's offered-service menu and client service requests
(core/provider_service_menu.py), behind PROVIDER_FEATURES=service_menu.
Founder decision 27 Oct 2026, Part C. Real application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN = "psm-barn"
VET, VET2, OWNER, OUTSIDER, KID = "psm-vet", "psm-vet2", "psm-owner", "psm-outsider", "psm-kid"
ROLES = {VET: "veterinarian", VET2: "farrier", OWNER: "horse_owner", OUTSIDER: "horse_owner", KID: "horse_owner"}
# The other people an owner horse page admits or shows (seed_people): the kid's guardian, a lessee of Bella, and staff.
PARENT, LESSEE, MANAGER = "psm-parent", "psm-lessee", "psm-manager"
MORE = {PARENT: "parent", LESSEE: "horse_owner", MANAGER: "barn_manager"}
ELIGIBILITY = "/api/me/provider-service-requests/eligibility"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_menu")


def h(uid):
    role = ROLES.get(uid) or MORE[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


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


def seed_people(db):
    """As the server records them: the kid's profile (linked_user_id, as issue-login writes it) with an active
    guardian link, and an active lease of Bella (core/leasee_grants.py's grant row)."""
    for uid, role in MORE.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "psm-sp-kid", "barn_id": BARN, "full_name": "Kid", "linked_user_id": KID,
                                    "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "psm-gl-kid", "barn_id": BARN, "student_profile_id": "psm-sp-kid",
                                  "guardian_user_id": PARENT, "relationship": "parent", "is_primary": True,
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["CONTACT"],
                                  "restricted_scopes": [], "restricted_workflows": [],
                                  "created_at": "2026-12-01T00:00:00+00:00"})
    ts = "2026-12-01T00:00:00+00:00"
    db.horse_access_grants.insert_one({"id": "psm-lease", "barn_id": BARN, "horse_id": "psm-h1", "grant_type": "lessee",
                                       "grantee_user_id": LESSEE, "grantee_email": None, "granted_by_user_id": OWNER,
                                       "granted_by_role": "owner", "status": "active", "scope": ["read", "request"],
                                       "starts_at": ts, "ends_at": None, "note": None, "history": [],
                                       "created_at": ts, "updated_at": ts, "activated_at": ts, "revoked_at": None})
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
    assert client.get(ELIGIBILITY, headers=h(OWNER), params={"horse_id": "psm-h1"}).status_code == 404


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
    (KID, "psm-h-kid", 403),        # a minor's request is made by their guardian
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


# Review findings on df6a7f7e, 27 Oct 2026.

@pytest.mark.parametrize("raw", [b"NaN", b"Infinity", b"0.001", b"0.004"])
def test_a_price_must_be_a_finite_amount_of_at_least_a_cent(client, isolated_app_database, enabled, raw):
    db = seed(isolated_app_database)
    body = b'{"name": "Float", "location_type": "clinic", "price_type": "fixed", "terms": "T", "price": ' + raw + b"}"
    r = client.post("/api/service-provider/service-menu", headers={**h(VET), "Content-Type": "application/json"},
                    content=body)
    assert r.status_code == 422, r.text
    assert db.provider_services.count_documents({}) == 0
    assert add(client, price=0.01).json()["price_cents"] == 1


@pytest.mark.parametrize("price", [10 ** 400, -10 ** 400, -int("9" * 308)])
def test_a_huge_whole_number_price_is_refused_not_a_500(client, isolated_app_database, enabled, price):
    seed(isolated_app_database)
    assert add(client, price=price).status_code == 422


def test_a_stale_form_is_refused_by_its_revision(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    row = add(client).json()
    url = f"/api/service-provider/service-menu/{row['id']}"
    assert row["revision"] == 1
    first = client.put(url, headers=h(VET), json={"name": "Tab one", "revision": 1})
    assert first.status_code == 200 and first.json()["revision"] == 2
    stale = client.put(url, headers=h(VET), json={"name": "Tab two", "revision": 1})
    assert stale.status_code == 409
    assert client.get("/api/service-provider/service-menu", headers=h(VET)).json()["items"][0]["name"] == "Tab one"


def test_a_replayed_id_must_ask_for_the_same_service(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = add(client).json()["id"]
    first = ask(client, custom_title="One", operation_id="op-y").json()["id"]
    assert ask(client, service_id=sid, operation_id="op-y").status_code == 409
    assert ask(client, custom_title="Another", operation_id="op-y").status_code == 409
    assert ask(client, custom_title="One", details="Something else", operation_id="op-y").status_code == 409
    assert ask(client, custom_title="One", operation_id="op-y").json()["id"] == first
    assert db.provider_service_requests.count_documents({}) == 1
    other = add(client, name="Shoeing").json()["id"]
    assert ask(client, service_id=sid, operation_id="op-z").status_code == 201
    assert ask(client, service_id=other, operation_id="op-z").status_code == 409


@pytest.mark.parametrize("field", ["owner_user_ids", "secondary_owner_ids"])
def test_a_stored_owner_list_that_is_not_a_list_is_not_ownership(client, isolated_app_database, enabled, field):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "psm-h1"}, {"$set": {field: f"xx-{OUTSIDER}-yy"}})
    assert ask(client, uid=OUTSIDER, custom_title="x").status_code == 404
    assert ask(client, custom_title="y").status_code == 201   # the primary owner still owns it
    db.horses.update_one({"id": "psm-h1"}, {"$set": {field: [OUTSIDER]}})
    assert ask(client, uid=OUTSIDER, custom_title="x").status_code == 201


def test_a_client_holds_a_bounded_number_of_waiting_requests(client, isolated_app_database, enabled, monkeypatch):
    from core import provider_service_menu as menu
    monkeypatch.setattr(menu, "MAX_OPEN_REQUESTS", 2)
    seed(isolated_app_database)
    first = ask(client, custom_title="1").json()["id"]
    ask(client, custom_title="2")
    assert ask(client, custom_title="3").status_code == 409
    assert ask(client, provider=VET2, custom_title="3").status_code == 201   # per provider
    client.post(f"/api/me/provider-service-requests/{first}/withdraw", headers=h(OWNER))
    assert ask(client, custom_title="3").status_code == 201


def test_terms_versions_are_capped(client, isolated_app_database, enabled, monkeypatch):
    from core import provider_service_menu as menu
    monkeypatch.setattr(menu, "MAX_TERMS_VERSIONS", 2)
    seed(isolated_app_database)
    url = f"/api/service-provider/service-menu/{add(client).json()['id']}"
    assert client.put(url, headers=h(VET), json={"terms": "Second"}).status_code == 200
    assert client.put(url, headers=h(VET), json={"terms": "Third"}).status_code == 409


def test_retire_is_idempotent_and_audited_once(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = add(client).json()["id"]
    for _ in range(2):
        r = client.post(f"/api/service-provider/service-menu/{sid}/retire", headers=h(VET))
        assert r.status_code == 200 and r.json()["active"] is False and "_retired_now" not in r.json()
    assert db.audit_log.count_documents({"action": "provider_service_menu.service_retired"}) == 1
    assert client.post(f"/api/service-provider/service-menu/{sid}/retire", headers=h(VET2)).status_code == 404


def test_requests_stay_with_their_provider_and_the_provider_sees_no_barn(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = ask(client, custom_title="Teeth").json()["id"]
    mine = client.get("/api/service-provider/service-requests", headers=h(VET)).json()["items"]
    assert [r["id"] for r in mine] == [rid] and "barn_id" not in mine[0]
    assert client.get("/api/service-provider/service-requests", headers=h(VET2)).json()["items"] == []
    decided = client.post(f"/api/service-provider/service-requests/{rid}/decision", headers=h(VET),
                          json={"decision": "accept"})
    assert decided.status_code == 200 and "barn_id" not in decided.json()
    assert client.post(f"/api/me/provider-service-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 409


def test_a_suspended_provider_has_no_menu(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    add(client)
    db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
    assert client.get(f"/api/provider-menus/{VET}", headers=h(OWNER)).status_code == 404
    assert ask(client, custom_title="x").status_code == 404


def test_a_co_owner_requests_and_a_leasee_does_not(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "psm-h1"}, {"$set": {"secondary_owner_ids": [OUTSIDER]}})
    assert ask(client, uid=OUTSIDER, custom_title="x").status_code == 201
    db.horses.update_one({"id": "psm-h1"}, {"$set": {"secondary_owner_ids": [], "lessee_user_ids": [OUTSIDER]}})
    assert ask(client, uid=OUTSIDER, custom_title="y").status_code == 404


def test_a_malformed_stored_service_does_not_break_the_menu(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    sid = add(client).json()["id"]
    db.provider_services.update_one({"id": sid}, {"$set": {"terms_versions": 7, "terms_version": "abc"}})
    menu = client.get(f"/api/provider-menus/{VET}", headers=h(OWNER))
    assert menu.status_code == 200 and menu.json()["services"][0]["terms"] is None
    r = client.put(f"/api/service-provider/service-menu/{sid}", headers=h(VET), json={"terms": "Fresh"})
    assert r.status_code == 200 and r.json()["terms"] == "Fresh" and r.json()["terms_version"] == 1


def test_the_providers_own_menu_lists_active_then_newest_first(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    old = add(client, name="Old").json()["id"]
    mid = add(client, name="Mid").json()["id"]
    new = add(client, name="New").json()["id"]
    client.post(f"/api/service-provider/service-menu/{mid}/retire", headers=h(VET))
    items = client.get("/api/service-provider/service-menu", headers=h(VET)).json()["items"]
    assert [i["id"] for i in items] == [new, old, mid]


@pytest.mark.parametrize("uid,horse,status", [
    (OWNER, "psm-h1", 201),        # the horse's direct owner
    (PARENT, "psm-h-kid", 201),    # the minor owner's verified guardian
    (PARENT, "psm-h1", 404),       # ... for a horse that isn't their ward's
    (LESSEE, "psm-h1", 404),       # an active lessee of the horse
    (MANAGER, "psm-h1", 404),      # barn staff
    (KID, "psm-h-kid", 403),       # the minor owner
    (VET2, "psm-h1", 403),         # a provider
    (OWNER, "psm-none", 404),      # a horse that does not exist
])
def test_the_eligibility_read_answers_exactly_as_a_request_would(client, isolated_app_database, enabled,
                                                                 uid, horse, status):
    db = seed_people(seed(isolated_app_database))
    read = client.get(ELIGIBILITY, headers=h(uid), params={"horse_id": horse})
    assert db.provider_service_requests.count_documents({}) == 0          # the read writes nothing
    sent = ask(client, uid=uid, horse_id=horse, custom_title="Teeth check")
    if status == 201:
        assert read.status_code == 200 and read.json() == {"horse_id": horse, "may_request": True, "providers": []}
        assert sent.status_code == 201
        return
    assert (read.status_code, read.json()["detail"]) == (sent.status_code, sent.json()["detail"])
    assert read.status_code == status
    assert db.provider_service_requests.count_documents({}) == 0


def test_the_eligibility_read_needs_a_horse(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert client.get(ELIGIBILITY, headers=h(OWNER)).status_code == 422


# ---- a minor owner's guardian asks (founder, 9 Dec 2026: "Yes") ------------------------------------------------------

LINK = {"id": "psm-gl-kid"}
PROVIDER_LIST = "/api/service-provider/service-requests"
MINE = "/api/me/provider-service-requests"


def decide(client, rid, decision="accept"):
    return client.post(f"{PROVIDER_LIST}/{rid}/decision", headers=h(VET), json={"decision": decision})


def ask_for_kid(client, uid=PARENT, **over):
    return ask(client, uid=uid, horse_id="psm-h-kid", **{"custom_title": "Teeth check", **over})


def test_a_guardians_request_records_who_asked_apart_from_whose_horse_it_is(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    sent = ask_for_kid(client)
    assert sent.status_code == 201, sent.text
    rid = sent.json()["id"]
    row = db.provider_service_requests.find_one({"id": rid})
    assert (row["requester_user_id"], row["requester_name"]) == (PARENT, PARENT.title())
    assert (row["requested_through"], row["on_behalf_of_user_ids"]) == ("guardian", [KID])
    assert row["horse_id"] == "psm-h-kid"
    listed = client.get(MINE, headers=h(PARENT))
    assert [r["id"] for r in listed.json()["items"]] == [rid]
    assert client.get(MINE, headers=h(KID)).json()["items"] == []     # the minor isn't the one who asked
    seen = client.get(PROVIDER_LIST, headers=h(VET))
    answered = decide(client, rid)
    assert answered.status_code == 200 and answered.json()["status"] == "accepted"
    for said in (sent, listed, seen, answered, client.get(MINE, headers=h(PARENT))):
        # The provider holds no grant on the pony, so isn't told who asked either (requester_name, below).
        assert (PARENT in said.text) is (said not in (seen, answered))
        assert KID not in said.text and KID.title() not in said.text
        assert "on_behalf_of" not in said.text and "requested_through" not in said.text
    trail = list(db.audit_log.find({"action": {"$regex": "^provider_service_menu"}, "resource_id": rid}))
    assert len(trail) == 2 and KID not in str(trail)


def test_an_owners_own_request_names_no_guardian(client, isolated_app_database, enabled):
    # A guardian who co-owns the horse asks in their own right, before acting for anyone.
    db = seed_people(seed(isolated_app_database))
    assert ask(client, custom_title="x").status_code == 201
    db.horses.update_one({"id": "psm-h-kid"}, {"$set": {"secondary_owner_ids": [PARENT]}})
    assert ask_for_kid(client).status_code == 201
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})   # theirs whatever becomes of the link
    assert len(client.get(MINE, headers=h(PARENT)).json()["items"]) == 1
    for row in list(db.provider_service_requests.find({})):
        assert (row["requested_through"], row["on_behalf_of_user_ids"]) == (None, None)
        assert decide(client, row["id"]).status_code == 200


@pytest.mark.parametrize("change", [
    {"status": "pending"}, {"status": "suspended"}, {"status": "revoked"}, {"disputed": True},
    {"expires_at": "2026-01-01T00:00:00+00:00"}, {"restricted_scopes": ["CONTACT"]}, {"authority_scopes": []},
    {"guardian_user_id": OUTSIDER},          # nobody's guardian here: someone else is
    {"student_profile_id": "psm-sp-other"},  # a different minor's guardian
])
def test_a_guardian_whose_link_does_not_stand_is_refused_by_the_read_and_the_request(client, isolated_app_database,
                                                                                     enabled, change):
    db = seed_people(seed(isolated_app_database))
    db.student_profiles.insert_one({"id": "psm-sp-other", "barn_id": BARN, "full_name": "Other",
                                    "minor_status": "minor_13_to_17"})
    db.horses.update_one({"id": "psm-h-kid"}, {"$set": {"guardian_user_id": PARENT}})   # named there is never enough
    assert client.get(ELIGIBILITY, headers=h(PARENT), params={"horse_id": "psm-h-kid"}).status_code == 200
    db.guardian_links.update_one(LINK, {"$set": change})
    read = client.get(ELIGIBILITY, headers=h(PARENT), params={"horse_id": "psm-h-kid"})
    sent = ask_for_kid(client)
    assert (read.status_code, read.json()["detail"]) == (404, "Horse not found")
    assert (sent.status_code, sent.json()["detail"]) == (404, "Horse not found")
    assert db.provider_service_requests.count_documents({}) == 0


def test_the_minor_is_told_their_guardian_asks(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    sent = ask_for_kid(client, uid=KID)
    assert (sent.status_code, sent.json()["detail"]) == (403, "A minor's request is made by their guardian.")
    assert db.provider_service_requests.count_documents({}) == 0


@pytest.mark.parametrize("account,known_only,owner,guardian", [
    ("no_age", False, 403, 201),
    ("no_age", True, 201, 404),
    ("unknown", False, 403, 201),
    ("unknown", True, 403, 404),   # neither, until an age is saved: as for Care's requests
])
def test_an_owner_of_unknown_age_and_their_guardian_never_both_ask(client, isolated_app_database, enabled, monkeypatch,
                                                                   account, known_only, owner, guardian):
    db = seed_people(seed(isolated_app_database))
    db.users.update_one({"id": KID}, {"$unset": {"minor_status": ""}} if account == "no_age"
                        else {"$set": {"minor_status": "unknown", "student_profile_id": "psm-sp-kid"}})
    db.student_profiles.update_one({"id": "psm-sp-kid"}, {"$unset": {"minor_status": ""}})
    if known_only:
        monkeypatch.setenv("HLC_FEATURES", "known_minor_guardians")
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    assert (ask_for_kid(client, uid=KID).status_code, ask_for_kid(client).status_code) == (owner, guardian)


def test_a_guardians_request_stays_theirs_when_the_owner_turns_18_with_the_link_kept(
        client, isolated_app_database, enabled):
    """Guardian access doesn't end at 18 (the owner, 21 Dec 2026; the lead on #1672, 7907057020). With the link kept the
    parent still stands for the owner, so their request stays theirs and stays open. A link that no longer stands still
    lapses it (below)."""
    db = seed_people(seed(isolated_app_database))
    rid = ask_for_kid(client, operation_id="op-grown").json()["id"]
    db.student_profiles.update_one({"id": "psm-sp-kid"}, {"$set": {"minor_status": "adult"}})
    db.users.update_one({"id": KID}, {"$set": {"minor_status": "adult"}})
    assert [r["id"] for r in client.get(MINE, headers=h(PARENT)).json()["items"]] == [rid]
    waiting = client.get(PROVIDER_LIST, headers=h(VET), params={"status": "submitted"}).json()["items"]
    assert [r["id"] for r in waiting] == [rid]                       # reading the list closes nothing
    assert decide(client, rid).status_code == 200
    assert db.provider_service_requests.find_one({"id": rid})["status"] == "accepted"


@pytest.mark.parametrize("lapse", ["suspended", "disputed", "account", "sold"])
def test_a_guardians_request_is_theirs_only_while_they_stand_for_the_owner(client, isolated_app_database, enabled,
                                                                           lapse):
    db = seed_people(seed(isolated_app_database))
    answered = ask_for_kid(client, custom_title="Answered while standing").json()["id"]
    assert decide(client, answered).status_code == 200
    rid = ask_for_kid(client, operation_id="op-lapse").json()["id"]
    listed_only = ask_for_kid(client, custom_title="Only listed").json()["id"]
    own = ask(client, custom_title="An owner's own").json()["id"]
    collection, which, change = {
        "suspended": (db.guardian_links, LINK, {"status": "suspended"}),
        "disputed": (db.guardian_links, LINK, {"disputed": True}),
        "account": (db.users, {"id": PARENT}, {"account_status": "suspended"}),
        "sold": (db.horses, {"id": "psm-h-kid"}, {"owner_id": OUTSIDER})}[lapse]
    collection.update_one(which, {"$set": change})
    if lapse != "account":   # an ended account can't sign in at all
        assert client.get(MINE, headers=h(PARENT)).json()["items"] == []
        assert client.post(f"{MINE}/{rid}/withdraw", headers=h(PARENT)).status_code == 409
        again = ask_for_kid(client, operation_id="op-lapse")
        assert (again.status_code, again.json()["detail"]) == (404, "Horse not found")
    assert db.provider_service_requests.find_one({"id": rid})["status"] == "submitted"   # nothing has closed it yet
    refused = decide(client, rid)
    assert (refused.status_code, refused.json()["detail"]) \
        == (409, "This request has already been decided or withdrawn.")
    waiting = client.get(PROVIDER_LIST, headers=h(VET), params={"status": "submitted"}).json()["items"]
    assert [r["id"] for r in waiting] == [own]                       # reading the list closes the other one
    items = client.get(PROVIDER_LIST, headers=h(VET)).json()["items"]
    assert {r["id"]: r["status"] for r in items} == {answered: "accepted", rid: "withdrawn",
                                                     listed_only: "withdrawn", own: "submitted"}
    assert "closed" not in str(items)
    for status, found in (("withdrawn", {rid, listed_only}), ("closed", set())):
        filtered = client.get(PROVIDER_LIST, headers=h(VET), params={"status": status}).json()["items"]
        assert {r["id"] for r in filtered} == found, status
    assert {r["status"] for r in db.provider_service_requests.find({"id": {"$in": [rid, listed_only]}})} == {"closed"}
    closes = list(db.audit_log.find({"action": "provider_service_menu.request_closed"}, {"_id": 0}))
    assert sorted(e["resource_id"] for e in closes) == sorted([rid, listed_only])   # each once
    assert {e["actor_role"] for e in closes} == {"system"} and {e["barn_id"] for e in closes} == {BARN}
    assert KID not in str(closes)
    assert decide(client, own).status_code == 200


@pytest.mark.parametrize("first", ["withdrawn", "accepted", "declined", "submitted"])
def test_the_providers_first_read_ends_a_lapsed_request_whatever_it_filters(client, isolated_app_database, enabled,
                                                                            first):
    db = seed_people(seed(isolated_app_database))
    rid = ask_for_kid(client).json()["id"]
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    read = client.get(PROVIDER_LIST, headers=h(VET), params={"status": first}).json()["items"]
    assert [(r["id"], r["status"]) for r in read] == ([(rid, "withdrawn")] if first == "withdrawn" else [])
    assert db.provider_service_requests.find_one({"id": rid})["status"] == "closed"
    assert db.audit_log.count_documents({"action": "provider_service_menu.request_closed", "resource_id": rid}) == 1


def test_a_guardian_who_owns_the_horse_by_now_keeps_the_request_when_the_link_ends(client, isolated_app_database,
                                                                                   enabled):
    db = seed_people(seed(isolated_app_database))
    rid = ask_for_kid(client).json()["id"]
    db.horses.update_one({"id": "psm-h-kid"}, {"$set": {"secondary_owner_ids": [PARENT]}})
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    assert [r["id"] for r in client.get(MINE, headers=h(PARENT)).json()["items"]] == [rid]
    assert decide(client, rid).status_code == 200


def test_a_closed_request_stays_closed_and_the_guardian_asks_again(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    rid = ask_for_kid(client).json()["id"]
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    assert client.get(PROVIDER_LIST, headers=h(VET)).json()["items"][0]["status"] == "withdrawn"
    db.guardian_links.update_one(LINK, {"$set": {"status": "active"}})
    assert decide(client, rid).status_code == 409
    assert client.post(f"{MINE}/{rid}/withdraw", headers=h(PARENT)).status_code == 409
    fresh = ask_for_kid(client).json()["id"]
    assert {r["id"]: r["status"] for r in client.get(MINE, headers=h(PARENT)).json()["items"]} \
        == {rid: "withdrawn", fresh: "submitted"}
    assert decide(client, fresh).status_code == 200


def another_kid(db, guardian):
    """A second minor with a horse of their own, recorded as seed_people records the first."""
    db.users.insert_one({"id": "psm-sib", "barn_id": BARN, "role": "horse_owner", "full_name": "Sib",
                         "email": "psm-sib@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "minor_13_to_17"})
    db.student_profiles.insert_one({"id": "psm-sp-sib", "barn_id": BARN, "full_name": "Sib",
                                    "linked_user_id": "psm-sib", "minor_status": "minor_13_to_17"})
    link = db.guardian_links.find_one(LINK, {"_id": 0})
    db.guardian_links.insert_one({**link, "id": "psm-gl-sib", "student_profile_id": "psm-sp-sib",
                                  "guardian_user_id": guardian})
    db.horses.insert_one({"id": "psm-h-sib", "barn_id": BARN, "name": "Cob", "owner_id": "psm-sib"})


def test_a_request_made_for_one_ward_is_not_the_guardians_once_the_horse_is_anothers(client, isolated_app_database,
                                                                                     enabled):
    db = seed_people(seed(isolated_app_database))
    another_kid(db, PARENT)
    rid = ask_for_kid(client).json()["id"]
    db.horses.update_one({"id": "psm-h-kid"}, {"$set": {"owner_id": "psm-sib"}})
    assert client.get(MINE, headers=h(PARENT)).json()["items"] == []
    assert client.post(f"{MINE}/{rid}/withdraw", headers=h(PARENT)).status_code == 409
    fresh = ask_for_kid(client).json()["id"]
    assert db.provider_service_requests.find_one({"id": fresh})["on_behalf_of_user_ids"] == ["psm-sib"]
    assert [r["id"] for r in client.get(MINE, headers=h(PARENT)).json()["items"]] == [fresh]
    assert (decide(client, rid).status_code, decide(client, fresh).status_code) == (409, 200)


def test_each_guardian_of_a_minor_holds_only_their_own_request(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    link = db.guardian_links.find_one(LINK, {"_id": 0})
    db.guardian_links.insert_one({**link, "id": "psm-gl-two", "guardian_user_id": OUTSIDER, "is_primary": False})
    first, second = ask_for_kid(client).json()["id"], ask_for_kid(client, uid=OUTSIDER).json()["id"]
    assert [r["id"] for r in client.get(MINE, headers=h(PARENT)).json()["items"]] == [first]
    assert client.post(f"{MINE}/{second}/withdraw", headers=h(PARENT)).status_code == 409
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    assert (decide(client, first).status_code, decide(client, second).status_code) == (409, 200)


def test_a_minor_who_is_someones_guardian_still_does_not_ask(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    another_kid(db, KID)
    read = client.get(ELIGIBILITY, headers=h(KID), params={"horse_id": "psm-h-sib"})
    sent = ask(client, uid=KID, horse_id="psm-h-sib", custom_title="Teeth check")
    for refused in (read, sent):
        assert (refused.status_code, refused.json()["detail"]) == (403, "A minor's request is made by their guardian.")
    assert db.provider_service_requests.count_documents({}) == 0


def test_requests_that_lapsed_do_not_fill_the_guardians_waiting_limit(client, isolated_app_database, enabled,
                                                                      monkeypatch):
    from core import provider_service_menu as menu
    monkeypatch.setattr(menu, "MAX_OPEN_REQUESTS", 2)
    db = seed_people(seed(isolated_app_database))
    lapsed = [ask_for_kid(client).json()["id"] for _ in range(2)]
    db.horses.update_one({"id": "psm-h1"}, {"$set": {"secondary_owner_ids": [PARENT]}})
    assert ask(client, uid=PARENT, custom_title="Mine").status_code == 409   # both still stand, so both count
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    own = ask(client, uid=PARENT, custom_title="Mine")
    assert own.status_code == 201, own.text
    states = {r["id"]: r["status"] for r in list(db.provider_service_requests.find({}))}
    assert states == {lapsed[0]: "closed", lapsed[1]: "closed", own.json()["id"]: "submitted"}


def test_a_request_from_before_guardians_could_ask_is_the_owners_as_it_was(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    kept, withdrawn = [ask(client, custom_title=title).json()["id"] for title in ("Kept", "Withdrawn")]
    db.provider_service_requests.update_many({}, {"$unset": {"requested_through": "", "on_behalf_of_user_ids": ""}})
    db.horses.update_one({"id": "psm-h1"}, {"$set": {"owner_id": OUTSIDER}})   # theirs because they asked, as before
    assert {r["id"] for r in client.get(MINE, headers=h(OWNER)).json()["items"]} == {kept, withdrawn}
    assert client.post(f"{MINE}/{withdrawn}/withdraw", headers=h(OWNER)).status_code == 200
    items = client.get(PROVIDER_LIST, headers=h(VET)).json()["items"]
    assert {r["id"]: r["status"] for r in items} == {kept: "submitted", withdrawn: "withdrawn"}
    assert decide(client, kept).status_code == 200


def test_the_provider_still_reads_the_list_when_a_guardian_cannot_be_checked(client, isolated_app_database, enabled,
                                                                             monkeypatch):
    from core import provider_service_menu as menu
    db = seed_people(seed(isolated_app_database))
    ids = {ask_for_kid(client).json()["id"], ask(client, custom_title="An owner's own").json()["id"]}

    async def unreadable(*_args, **_kwargs):
        raise RuntimeError("the guardian links can't be read")
    monkeypatch.setattr(menu, "_wards", unreadable)
    items = client.get(PROVIDER_LIST, headers=h(VET)).json()["items"]
    assert {r["id"]: r["status"] for r in items} == dict.fromkeys(ids, "submitted")
    assert db.provider_service_requests.count_documents({"status": "submitted"}) == 2


def test_a_closed_request_reads_to_the_provider_exactly_as_a_withdrawn_one(client, isolated_app_database, enabled):
    """The same fields, and the same values apart from ids and dates; the same refusal when it is answered."""
    db = seed_people(seed(isolated_app_database))
    closed, withdrawn = [ask_for_kid(client).json()["id"] for _ in range(2)]
    owners = ask(client, custom_title="An owner's own").json()["id"]
    assert client.post(f"{MINE}/{withdrawn}/withdraw", headers=h(PARENT)).status_code == 200
    assert client.post(f"{MINE}/{owners}/withdraw", headers=h(OWNER)).status_code == 200
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    rows = {r["id"]: r for r in client.get(PROVIDER_LIST, headers=h(VET)).json()["items"]}
    stored = db.provider_service_requests.find_one({"id": closed})
    assert (stored["status"], stored["closed_reason"]) == ("closed", "asker_no_longer_speaks") and stored["closed_at"]

    def same(row):
        return {k: v for k, v in row.items() if k not in ("id", "created_at", "updated_at")}
    assert same(rows[closed]) == same(rows[withdrawn]) and rows[closed]["status"] == "withdrawn"
    assert set(rows[closed]) == set(rows[withdrawn]) == set(rows[owners])
    for decision in ("accept", "decline"):
        body = {"decision": decision, "note": "No"}
        refused = [client.post(f"{PROVIDER_LIST}/{rid}/decision", headers=h(VET), json=body)
                   for rid in (closed, withdrawn, owners)]
        assert [(r.status_code, r.json()["detail"]) for r in refused] \
            == [(409, "This request has already been decided or withdrawn.")] * 3, decision


def test_a_request_the_server_ended_reads_as_withdrawn_to_everyone_and_nothing_else_about_it_is_served(
        client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))

    def asked(n):
        return ask_for_kid(client, custom_title=f"Help {n}", operation_id=f"op-{n}").json()
    ended = asked(0)["id"]
    db.guardian_links.update_one(LINK, {"$set": {"status": "suspended"}})
    assert client.get(PROVIDER_LIST, headers=h(VET)).json()["items"][0]["status"] == "withdrawn"
    assert db.provider_service_requests.find_one({"id": ended})["status"] == "closed"
    db.guardian_links.update_one(LINK, {"$set": {"status": "active"}})   # so the guardian reads all three
    withdrawn, waiting = asked(1)["id"], asked(2)["id"]
    assert client.post(f"{MINE}/{withdrawn}/withdraw", headers=h(PARENT)).status_code == 200

    def listed(uid, path, **params):
        got = client.get(path, headers=h(uid), params=params)
        assert got.status_code == 200, got.text
        return {r["id"]: r for r in got.json()["items"]}
    for rows in (listed(VET, PROVIDER_LIST), listed(PARENT, MINE)):
        assert {rid: rows[rid]["status"] for rid in rows} \
            == {ended: "withdrawn", withdrawn: "withdrawn", waiting: "submitted"}
        assert set(rows[ended]) == set(rows[withdrawn]) == set(rows[waiting])
        for row in rows.values():
            assert not {"requested_through", "on_behalf_of_user_ids", "closed_reason", "closed_at"} & set(row)
    retried = [asked(n) for n in range(2)]
    assert [(r["id"], r["status"]) for r in retried] == [(ended, "withdrawn"), (withdrawn, "withdrawn")]
    assert set(retried[0]) == set(retried[1]) == set(rows[waiting])
    assert set(listed(VET, PROVIDER_LIST, status="withdrawn")) == {ended, withdrawn}
    assert set(listed(VET, PROVIDER_LIST, status="submitted")) == {waiting}
    assert listed(VET, PROVIDER_LIST, status="closed") == {}
    refused = decide(client, ended)
    assert (refused.status_code, refused.json()["detail"]) \
        == (409, "This request has already been decided or withdrawn.")
    answered = decide(client, waiting)
    assert answered.status_code == 200 and not {"requested_through", "on_behalf_of_user_ids"} & set(answered.json())


# ---- the providers an owner may ask: everyone holding a current grant on the horse, with a visit or not --------------

def grant(db, uid, horse="psm-h1", **over):
    """An FD-27 provider grant, as horse_ledger_grants stores one; ``redactions`` is what its grantor hides."""
    row = {"id": f"g-{uid}-{horse}", "horse_id": horse, "barn_id": BARN, "grant_type": "ledger_view",
           "category": "provider", "grantee_user_id": uid, "status": "active", **over}
    db.horse_access_grants.insert_one(dict(row))
    return {"id": row["id"]}


def providers_for(client, uid=OWNER, horse="psm-h1"):
    got = client.get(ELIGIBILITY, headers=h(uid), params={"horse_id": horse})
    assert got.status_code == 200, got.text
    return got.json()["providers"]


def test_the_owner_is_offered_a_provider_with_a_grant_and_no_visit(client, isolated_app_database, enabled):
    """Provider visits are off here, and there is no visit: the grant alone lists the provider, whose menu then opens
    and takes a request."""
    db = seed(isolated_app_database)
    grant(db, VET)
    db.horse_provider_assignments.insert_one({"id": "a-2", "horse_id": "psm-h1", "barn_id": BARN, "category": "farrier",
                                              "provider_user_id": VET2, "status": "active"})
    assert providers_for(client) == [{"id": VET, "name": VET.title(), "shows_name": True},
                                     {"id": VET2, "name": VET2.title(), "shows_name": True}]
    sid = add(client).json()["id"]
    assert [s["id"] for s in client.get(f"/api/provider-menus/{VET}", headers=h(OWNER)).json()["services"]] == [sid]
    assert ask(client, service_id=sid).status_code == 201
    assert db.provider_visits.count_documents({}) == 0


@pytest.mark.parametrize("why", ["ended", "another_horse", "owner_removed", "suspended", "old_barn", "not_a_provider"])
def test_a_provider_with_no_current_grant_on_the_horse_is_not_offered(client, isolated_app_database, enabled, why):
    db = seed(isolated_app_database)
    grant(db, VET2)   # the control: this one is offered throughout
    if why == "another_horse":
        grant(db, VET, "psm-h-kid")
    else:
        grant(db, OUTSIDER if why == "not_a_provider" else VET,
              **{"ended": {"status": "revoked"}, "old_barn": {"barn_id": "psm-elsewhere"}}.get(why, {}))
    if why == "owner_removed":
        db.horses.update_one({"id": "psm-h1"}, {"$set": {"removed_custodian_user_ids": [VET]}})
    if why == "suspended":
        db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
    assert [p["id"] for p in providers_for(client)] == [VET2]


def test_a_minor_owners_guardian_is_offered_the_providers_and_the_minor_is_not(client, isolated_app_database, enabled):
    db = seed_people(seed(isolated_app_database))
    grant(db, VET, "psm-h-kid")
    assert [p["id"] for p in providers_for(client, PARENT, "psm-h-kid")] == [VET]
    for uid, horse in ((KID, "psm-h-kid"), (LESSEE, "psm-h1"), (MANAGER, "psm-h1"), (OUTSIDER, "psm-h1")):
        refused = client.get(ELIGIBILITY, headers=h(uid), params={"horse_id": horse})
        assert refused.status_code in (403, 404) and "providers" not in refused.json() and VET not in refused.text, uid


# ---- who asked, as the provider reads it: named only by a current grant that shows the owner -------------------------

def seen_by_provider(client, rid, uid=VET):
    got = client.get(PROVIDER_LIST, headers=h(uid))
    assert got.status_code == 200, got.text
    return next(r for r in got.json()["items"] if r["id"] == rid), got.text


HIDES_OWNER = {"redactions": ["owner_identity"]}


def test_a_grant_that_shows_the_owner_shows_who_asked_but_never_their_account_id(client, isolated_app_database,
                                                                                 enabled):
    db = seed(isolated_app_database)
    grant(db, VET)
    rid = ask(client, custom_title="Teeth").json()["id"]
    row, text = seen_by_provider(client, rid)
    assert row["requester_name"] == OWNER.title()
    answered = decide(client, rid)
    assert answered.status_code == 200 and answered.json()["requester_name"] == OWNER.title()
    for said in (text, answered.text):
        assert "requester_user_id" not in said and OWNER not in said
    # The person who asked still reads their own request whole, and the record keeps who it was.
    mine = client.get(MINE, headers=h(OWNER)).json()["items"][0]
    stored = db.provider_service_requests.find_one({"id": rid})
    assert (mine["requester_user_id"], stored["requester_user_id"], stored["requester_name"]) \
        == (OWNER, OWNER, OWNER.title())


@pytest.mark.parametrize("case", ["hidden", "ended", "never", "owner_removed", "old_barn", "horse_gone"])
def test_without_a_current_grant_that_shows_the_owner_the_provider_is_not_told_who_asked(
        client, isolated_app_database, enabled, case):
    """Hidden by the grant, or no grant that stands: one answer for each, for an owner and for a minor's guardian, so
    it says nothing about which it is."""
    db = seed_people(seed(isolated_app_database))
    for horse in ("psm-h1", "psm-h-kid"):
        if case != "never":
            grant(db, VET, horse, **{"hidden": HIDES_OWNER, "ended": {"status": "revoked", **HIDES_OWNER},
                                     "old_barn": {"barn_id": "psm-elsewhere"}}.get(case, {}))
    # With the horse gone, only the owner's own request: a guardian's ends when the horse is gone (_still_theirs), and
    # one on the minor's horse, still standing, would rightly name the guardian in the same list.
    sent = [ask(client, custom_title="Teeth").json()]
    if case != "horse_gone":
        sent.append(ask_for_kid(client, custom_title="Teeth").json())
    if case == "owner_removed":
        db.horses.update_many({}, {"$set": {"removed_custodian_user_ids": [VET]}})
    if case == "horse_gone":
        db.horses.delete_one({"id": "psm-h1"})
    rows = []
    for request in sent:
        row, text = seen_by_provider(client, request["id"])
        answered = decide(client, request["id"])
        assert answered.status_code == 200, answered.text
        assert row["requester_name"] is None and answered.json()["requester_name"] is None
        for said in (text, answered.text):
            for uid in (OWNER, PARENT, KID):
                assert uid not in said and uid.title() not in said
        rows.append(row)
    if len(rows) == 2:
        differs = {k for k in rows[0] if rows[0][k] != rows[1].get(k)}
        assert set(rows[0]) == set(rows[1]) and differs == {"id", "horse_id", "horse_name", "created_at", "updated_at"}


def test_what_the_provider_is_told_follows_the_grant_as_it_is_now(client, isolated_app_database, enabled):
    """Sent while a grant showed the owner: named only while one still does."""
    db = seed(isolated_app_database)
    held = grant(db, VET)
    rid = ask(client, custom_title="Teeth").json()["id"]
    assert seen_by_provider(client, rid)[0]["requester_name"] == OWNER.title()
    for change, named in (({"redactions": ["owner_identity"]}, False), ({"redactions": []}, True),
                          ({"barn_id": "psm-elsewhere"}, False), ({"barn_id": BARN}, True),
                          ({"status": "revoked"}, False)):
        db.horse_access_grants.update_one(held, {"$set": change})
        assert (seen_by_provider(client, rid)[0]["requester_name"] == OWNER.title()) is named, change


def test_a_request_sent_while_the_owner_was_hidden_never_names_who_asked(client, isolated_app_database, enabled):
    """The owner's form said the provider wouldn't see their name (request_eligibility's shows_name), so a grant that
    later shows the owner doesn't name them on that request. One sent after it does. A provider with no grant on the
    horse (a visit only) is told the same as a hidden one."""
    db = seed_people(seed(isolated_app_database))
    held = grant(db, VET, **HIDES_OWNER)
    hidden = ask(client, custom_title="Teeth").json()["id"]
    no_grant = ask(client, provider=VET2, custom_title="Teeth").json()["id"]
    db.horse_access_grants.update_one(held, {"$set": {"redactions": []}})
    grant(db, VET2)
    after = ask(client, custom_title="Shoes").json()["id"]
    assert seen_by_provider(client, hidden)[0]["requester_name"] is None
    assert seen_by_provider(client, no_grant, VET2)[0]["requester_name"] is None
    assert seen_by_provider(client, after)[0]["requester_name"] == OWNER.title()
    # What was decided is kept with the request, and never served to anyone.
    stored = {r["id"]: r["requester_named"] for r in db.provider_service_requests.find({}, {"_id": 0})}
    assert stored == {hidden: False, no_grant: False, after: True}
    for text in (client.get(PROVIDER_LIST, headers=h(VET)).text, client.get(MINE, headers=h(OWNER)).text,
                 decide(client, after).text):
        assert "requester_named" not in text


def test_a_grant_on_another_horse_names_nobody(client, isolated_app_database, enabled):
    """A grant counts only on the horse the request is about, when it is sent and when it is read."""
    db = seed_people(seed(isolated_app_database))
    grant(db, VET)                                  # Bella only
    sent_without = ask_for_kid(client).json()["id"]  # about Pony
    grant(db, VET, "psm-h-kid")
    read_without = ask_for_kid(client, custom_title="Shoes").json()["id"]
    assert seen_by_provider(client, sent_without)[0]["requester_name"] is None
    assert seen_by_provider(client, read_without)[0]["requester_name"] == PARENT.title()
    db.horse_access_grants.update_one({"id": f"g-{VET}-psm-h-kid"}, {"$set": {"status": "revoked"}})
    assert seen_by_provider(client, read_without)[0]["requester_name"] is None


def test_a_grant_from_the_next_owner_does_not_name_the_last_one(client, isolated_app_database, enabled):
    """A grant shows who owns the horse now. Someone who asked and then sold it is not who it shows."""
    db = seed_people(seed(isolated_app_database))
    for horse in ("psm-h1", "psm-h-kid"):
        grant(db, VET, horse)
    rid, kids = ask(client, custom_title="Teeth").json()["id"], ask_for_kid(client).json()["id"]
    assert decide(client, kids).status_code == 200   # answered, so it stays after the sale
    db.horses.update_many({}, {"$set": {"owner_id": OUTSIDER}})

    def names():
        return [seen_by_provider(client, one)[0]["requester_name"] for one in (rid, kids)]
    assert names() == [None, None]
    db.horses.update_many({}, {"$set": {"secondary_owner_ids": [OWNER, KID]}})   # a co-owner is an owner
    assert names() == [OWNER.title(), PARENT.title()]


def test_the_owner_is_told_which_providers_would_not_see_their_name(client, isolated_app_database, enabled):
    """``shows_name`` is what the provider's own read then does."""
    db = seed_people(seed(isolated_app_database))
    for horse in ("psm-h1", "psm-h-kid"):
        grant(db, VET, horse, **HIDES_OWNER)
        grant(db, VET2, horse)
    for uid, horse in ((OWNER, "psm-h1"), (PARENT, "psm-h-kid")):
        told = {p["id"]: p["shows_name"] for p in providers_for(client, uid, horse)}
        assert told == {VET: False, VET2: True}
        for provider, shows in told.items():
            rid = ask(client, uid=uid, provider=provider, horse_id=horse, custom_title="Teeth").json()["id"]
            assert (seen_by_provider(client, rid, provider)[0]["requester_name"] is not None) is shows


def test_an_open_grant_beside_a_hiding_one_shows_the_owner(client, isolated_app_database, enabled):
    # As every other provider read (provider_access.grant_redactions): the barn's own assignment lifts it.
    db = seed(isolated_app_database)
    grant(db, VET, **HIDES_OWNER)
    db.horse_provider_assignments.insert_one({"id": "a-1", "horse_id": "psm-h1", "barn_id": BARN, "category": "vet",
                                              "provider_user_id": VET, "status": "active"})
    assert providers_for(client) == [{"id": VET, "name": VET.title(), "shows_name": True}]
    rid = ask(client, custom_title="Teeth").json()["id"]
    assert seen_by_provider(client, rid)[0]["requester_name"] == OWNER.title()


def test_requests_are_still_read_and_answered_when_the_grants_cannot_be(
        client, isolated_app_database, enabled, monkeypatch):
    """Then nobody is named, and an answer already saved isn't reported as failed."""
    from core import horse_granted_providers as granted
    db = seed(isolated_app_database)
    grant(db, VET)
    rid = ask(client, custom_title="Teeth").json()["id"]

    async def unreadable(*_args, **_kwargs):
        raise RuntimeError("the grants can't be read")
    monkeypatch.setattr(granted, "provider_grants", unreadable)
    assert seen_by_provider(client, rid)[0]["requester_name"] is None
    answered = decide(client, rid)
    assert answered.status_code == 200, answered.text
    assert (answered.json()["status"], answered.json()["requester_name"]) == ("accepted", None)
