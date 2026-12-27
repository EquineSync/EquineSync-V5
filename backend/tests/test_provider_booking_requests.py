"""FF-27-R009 booking requests from the provider directory, first part (B1): a provider's opt-in, the owner side's
request, the provider's decline, withdrawal, expiry and lapse (core/provider_booking_requests.py,
routes/provider_booking_requests.py). Behind PROVIDER_FEATURES=directory_bookings, honoured only with ``directory``.

Founder decision 27 Oct 2026 (FOUNDER_ROW_DECISIONS row 1): "Build dormant now." Acceptance FF-27-AC009: a visit
asked for while availability is unknown and no horse grant exists stays pending with unknown availability, and no
confirmed appointment or private horse record access is made. Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core import privileged_session
from core.auth import create_token

BARN, OTHER = "bk-barn", "bk-barn-2"
VET, FARRIER, VET3, OWNER, OWNER2, MANAGER, ADMIN = (
    "bk-vet", "bk-farrier", "bk-vet3", "bk-owner", "bk-owner-2", "bk-manager", "bk-admin")
RECORD = "bk-record"   # a person on the horse's owner record, not named on the horse itself
TRAINER, TRAINER2, OUT_MANAGER = "bk-trainer", "bk-trainer-2", "bk-out-manager"
ROLES = {VET: ("veterinarian", BARN), FARRIER: ("farrier", BARN), VET3: ("veterinarian", BARN),
         OWNER: ("horse_owner", BARN), OWNER2: ("horse_owner", BARN), MANAGER: ("barn_manager", BARN),
         ADMIN: ("admin", BARN), RECORD: ("horse_owner", BARN), TRAINER: ("trainer", BARN),
         TRAINER2: ("trainer", BARN), OUT_MANAGER: ("barn_manager", OTHER)}
SWITCHES = "directory,directory_bookings,service_menu"
PROVIDER_ROLES = ("veterinarian", "farrier", "service_provider")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", SWITCHES)


@pytest.fixture(autouse=True)
def step_ups(monkeypatch):
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})


def h(uid):
    role, barn = ROLES[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Booking Barn", "status": "active", "timezone": "America/New_York"},
                          {"id": OTHER, "name": "Other Barn", "status": "active"}])
    for uid, (role, barn) in ROLES.items():
        row = {"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
               "email_verified": True, "account_status": "active", "role_status": "active"}
        if uid == ADMIN:
            row["platform_role"] = "platform_admin"
        if role in PROVIDER_ROLES:   # FF-27-R001: a listing is for providers on the Provider plan
            row.update(subscription_plan_code="service_provider_premium", subscription_status="active")
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.owners.insert_one({"id": "bk-owner-record", "barn_id": BARN, "name": "Record Family", "user_id": RECORD})
    db.horses.insert_many([
        {"id": "bk-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
        {"id": "bk-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER},
        {"id": "bk-h3", "barn_id": OTHER, "name": "Far", "owner_id": OWNER},
        {"id": "bk-h4", "barn_id": BARN, "name": "Dancer", "owner_id": OWNER2},
        {"id": "bk-h5", "barn_id": BARN, "name": "Echo", "owner_id": "bk-owner-record"}])
    # The horses in TRAINER's program today (core/trainer_authority.is_enrolled): Bella and Comet.
    db.training_enrollments.insert_many([
        {"id": f"bk-ten-{h}", "barn_id": BARN, "horse_id": h, "trainer_user_id": TRAINER, "state": "accepted",
         "effective_from": "2020-01-01", "effective_to": None, "create_request_id": f"bk-req-{h}"}
        for h in ("bk-h1", "bk-h2")])
    return db


def later(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


def listing(client, uid=VET, name="Bluegrass Equine Vet"):
    """Publish a listing for ``uid`` (draft, submit, a reviewer's publish) and return its id."""
    fields = {"display_name": {"value": name, "public": True}, "bio": {"value": "Ambulatory practice", "public": True},
              "service_area_states": {"value": ["KY"], "public": True}}
    vid = client.put("/api/service-provider/directory/listing/draft", headers=h(uid), json={"fields": fields}).json()["id"]
    assert client.post("/api/service-provider/directory/listing/submit", headers=h(uid)).status_code == 200
    r = client.post(f"/api/admin/provider-directory/versions/{vid}/decision", headers=h(ADMIN),
                    json={"decision": "publish", "reason": "Meets the listing rules"})
    assert r.status_code == 200, r.text
    return client.get("/api/service-provider/directory/listing", headers=h(uid)).json()["listing"]["id"]


def open_bookings(client, uid=VET, value=True):
    return client.put("/api/service-provider/directory/listing/bookings", headers=h(uid), json={"open": value})


def ready(client, uid=VET, **kw):
    lid = listing(client, uid, **kw)
    assert open_bookings(client, uid).status_code == 200
    return lid


def body(**over):
    out = {"horse_ids": ["bk-h1"], "custom_title": "Spring vaccinations", "details": "Two horses due in May",
           "preferred_timing": {"mode": "window", "window_start": later(days=6), "window_end": later(days=6, hours=4)},
           "respond_by": later(days=3), "note": "Gate code at the office"}
    out.update(over)
    return out


def send(client, lid, uid=OWNER, **over):
    return client.post(f"/api/directory/providers/{lid}/booking-requests", headers=h(uid), json=body(**over))


def provider_list(client, uid=VET):
    return client.get("/api/service-provider/booking-requests", headers=h(uid))


def mine(client, uid=OWNER):
    return client.get("/api/me/booking-requests", headers=h(uid))


def decline(client, rid, uid=VET, reason="Fully booked that week"):
    return client.post(f"/api/service-provider/booking-requests/{rid}/decline", headers=h(uid), json={"reason": reason})


def menu_service(client, uid=VET):
    r = client.post("/api/service-provider/service-menu", headers=h(uid), json={
        "name": "Spring shots", "description": "Core vaccines", "location_type": "barn_visit", "price_type": "fixed",
        "price": 90, "terms": "24h cancellation."})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---- the switch -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("switches", ["", "directory", "directory_bookings", "directory_bookings,service_menu"])
def test_every_route_is_404_unless_both_directory_and_bookings_are_on(client, isolated_app_database, monkeypatch,
                                                                     switches):
    seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", switches)
    calls = [client.get("/api/service-provider/directory/listing/bookings", headers=h(VET)),
             open_bookings(client),
             client.get("/api/directory/providers/pls_x/booking", headers=h(OWNER)),
             send(client, "pls_x"),
             mine(client),
             client.get("/api/me/booking-requests/pbk_x", headers=h(OWNER)),
             client.post("/api/me/booking-requests/pbk_x/withdraw", headers=h(OWNER)),
             provider_list(client),
             decline(client, "pbk_x")]
    assert [c.status_code for c in calls] == [404] * len(calls)


# ---- the provider's opt-in --------------------------------------------------------------------------------------

def test_a_provider_opts_in_and_out_on_their_own_listing(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert open_bookings(client).status_code == 409                       # no listing yet
    lid = listing(client)
    assert client.get("/api/service-provider/directory/listing/bookings", headers=h(VET)).json()["open"] is False
    assert client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).json()["taking_requests"] is False
    assert send(client, lid).status_code == 409                           # off by default: opt-in only
    assert open_bookings(client).json()["open"] is True
    assert client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).json()["taking_requests"] is True
    assert open_bookings(client, value=False).json()["open"] is False     # revocable at any time
    assert send(client, lid).status_code == 409
    assert open_bookings(client, OWNER).status_code == 403                # only a provider
    assert open_bookings(client, value="yes").status_code == 422
    db = isolated_app_database
    assert [r["action"] for r in db.audit_log.find({"resource_id": lid, "action": {"$regex": "bookings_"}}).sort("ts", 1)] == [
        "provider_directory.bookings_opened", "provider_directory.bookings_closed"]


def test_opting_in_changes_nothing_about_search_order_or_fields(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    listing(client, VET, name="Zebra Vets")
    listing(client, VET3, name="Alpine Vets")
    before = client.get("/api/directory/providers", headers=h(OWNER)).json()
    open_bookings(client, VET)
    after = client.get("/api/directory/providers", headers=h(OWNER)).json()
    assert after == before                                                # no boost, no new field, same order
    assert [i["display_name"] for i in after["items"]] == ["Alpine Vets", "Zebra Vets"]
    assert after["ordering"]["paid_placement"] is False


def test_the_booking_form_shows_the_listing_menu_credentials_and_that_nothing_is_confirmed(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    sid = menu_service(client)
    db.provider_credentials.insert_one({"id": "pcred_p1", "provider_user_id": VET, "kind": "veterinary_license",
                                        "credential_label": "DVM", "jurisdiction": "KY", "status": "pending_review",
                                        "created_at": later(days=-1)})
    form = client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).json()
    assert form["listing"]["display_name"] == "Bluegrass Equine Vet"
    assert [s["id"] for s in form["services"]] == [sid] and form["custom_request"]["available"] is True
    assert form["credentials"]["credentials"][0]["status"] == "pending" and form["credentials"]["adverse"] is False
    assert form["credential_warning"] == [] and form["credential_warning_text"] is None   # pending warns of nothing
    assert form["availability"] == "unknown" and "does not book" in form["explanation"]


# ---- FF-27-AC009: pending, availability unknown, nothing fabricated -----------------------------------------

def test_a_request_without_a_grant_stays_pending_with_unknown_availability_and_fabricates_nothing(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    r = send(client, lid, horse_ids=["bk-h1", "bk-h2"])
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["status"] == "requested" and row["availability"] == "unknown"
    # Nothing is booked, granted or charged by a request.
    for collection in ("provider_visits", "provider_visit_requests", "horse_provider_assignments",
                       "horse_access_grants", "provider_client_requests", "invoices"):
        assert db[collection].count_documents({}) == 0, collection
    # The provider sees what was asked, never a horse record, the barn or the requester's account id.
    item = provider_list(client).json()["items"][0]
    assert item["id"] == row["id"] and item["availability"] == "unknown" and item["status"] == "requested"
    assert item["horse_names"] == ["Bella", "Comet"] and item["horse_count"] == 2
    assert item["requester_name"] == OWNER.title()
    for hidden in ("horse_ids", "barn_id", "requester_user_id", "operation_id", "credentials_at_request"):
        assert hidden not in item, hidden
    center = client.get("/api/service-provider/operating-center", headers=h(VET))
    assert center.status_code == 200, center.text
    counts = center.json()["counts"]
    assert (counts["active_grants"], counts["shared_horses"]) == (0, 0)         # still no access to the horses
    # The owner sees their own request.
    assert [i["id"] for i in mine(client).json()["items"]] == [row["id"]]
    assert client.get(f"/api/me/booking-requests/{row['id']}", headers=h(OWNER)).json()["horse_ids"] == ["bk-h1", "bk-h2"]
    assert client.get(f"/api/me/booking-requests/{row['id']}", headers=h(OWNER2)).status_code == 404
    assert provider_list(client, FARRIER).json()["items"] == []
    assert db.audit_log.find_one({"action": "provider_booking_request.created", "resource_id": row["id"]})


def test_a_menu_service_is_kept_as_offered_with_its_terms_version(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    lid = ready(client)
    sid = menu_service(client)
    row = send(client, lid, service_id=sid, custom_title=None, details=None).json()
    assert row["service"]["id"] == sid and row["service"]["terms_version"] == 1 and row["custom_title"] is None
    client.put(f"/api/service-provider/service-menu/{sid}", headers=h(VET), json={"terms": "48h cancellation."})
    again = client.get(f"/api/me/booking-requests/{row['id']}", headers=h(OWNER)).json()
    assert again["service"]["terms_version"] == 1 and again["service"]["terms"] == "24h cancellation."
    assert send(client, lid, service_id="psv_missing", custom_title=None).status_code == 404
    other = menu_service(client, VET3)                                    # another provider's service
    assert send(client, lid, service_id=other, custom_title=None).status_code == 404


def test_the_requester_and_the_form_see_no_provider_account_or_record_ids(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    sid = menu_service(client)
    db.provider_credentials.insert_one({"id": "pcred_p2", "provider_user_id": VET, "kind": "veterinary_license",
                                        "credential_label": "DVM", "jurisdiction": "KY", "status": "pending_review",
                                        "created_at": later(days=-1)})
    form = client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).json()
    assert form["services"] and all("provider_user_id" not in x and "seller_id" not in x for x in form["services"])
    assert form["credentials"]["credentials"] and all("id" not in c for c in form["credentials"]["credentials"])
    row = send(client, lid, service_id=sid, custom_title=None, details=None).json()
    views = [row, client.get(f"/api/me/booking-requests/{row['id']}", headers=h(OWNER)).json(),
             mine(client).json()["items"][0]]
    for view in views:
        for hidden in ("provider_user_id", "requester_user_id", "operation_id", "version"):
            assert hidden not in view, hidden
        assert "provider_user_id" not in view["service"] and "seller_id" not in view["service"]
        assert view["credentials_at_request"]["credentials"][0]["status"] == "pending"
        assert all("id" not in c for c in view["credentials_at_request"]["credentials"])
        assert VET not in str(view)                                          # the provider's account id, anywhere


# ---- who may ask: founder B-Q1, 22 Nov 2026 10:53:28Z ----------------------------------------------------------

def test_the_owner_side_the_barns_management_and_the_horses_trainer_ask(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    assert send(client, lid, OWNER2, horse_ids=["bk-h1"]).status_code == 404       # someone else's horse
    assert send(client, lid, OWNER, horse_ids=["bk-h1", "bk-h4"]).status_code == 404   # one of the two isn't theirs
    assert send(client, lid, OUT_MANAGER, horse_ids=["bk-h1"]).status_code == 404  # another barn's management
    assert send(client, lid, TRAINER2, horse_ids=["bk-h1"]).status_code == 404     # a trainer here, not its trainer
    assert send(client, lid, TRAINER, horse_ids=["bk-h1", "bk-h4"]).status_code == 404   # Dancer isn't in the program
    assert send(client, lid, FARRIER, horse_ids=["bk-h1"]).status_code == 403      # a provider
    assert send(client, lid, OWNER, horse_ids=["bk-h1", "bk-h3"]).status_code == 422   # horses in two barns
    assert db.provider_booking_requests.count_documents({}) == 0
    made = {uid: send(client, lid, uid, horse_ids=horses).json() for uid, horses in (
        (OWNER, ["bk-h1"]), (RECORD, ["bk-h5"]), (MANAGER, ["bk-h1", "bk-h4"]), (TRAINER, ["bk-h1", "bk-h2"]))}
    assert {uid: row["requested_as"] for uid, row in made.items()} == {
        OWNER: "owner", RECORD: "owner", MANAGER: "management", TRAINER: "trainer"}


@pytest.mark.parametrize("guardians_on", [False, True], ids=["guardian-requests-off", "guardian-requests-on"])
def test_a_guardian_asks_only_while_guardian_visit_requests_are_on(client, isolated_app_database, monkeypatch,
                                                                    guardians_on):
    """Lead, 22 Nov 2026: "the owner side" reads as visit requests read it; a minor owner's verified guardian sends only
    while PROVIDER_FEATURES=guardian_visit_requests is on (C20), never more than visit requests give."""
    monkeypatch.setenv("PROVIDER_FEATURES", SWITCHES + (",guardian_visit_requests" if guardians_on else ""))
    db = seed(isolated_app_database)
    lid = ready(client)
    from core import care_item_instructions as cii
    real = cii.owner_side_basis

    async def basis(db, user, horse, barn_id, *, guardian_scope=None):
        if user.get("id") == OWNER2 and horse.get("id") == "bk-h1":
            return cii.OWNER_SIDE_GUARDIAN                                      # a minor owner's guardian
        return await real(db, user, horse, barn_id, guardian_scope=guardian_scope)

    async def verified(db, user, horse, barn_id, *, guardian_scope=None, known_only=False):
        return user.get("id") == OWNER2 and horse.get("id") == "bk-h1" and guardian_scope is not None
    monkeypatch.setattr(cii, "owner_side_basis", basis)
    monkeypatch.setattr(cii, "guardian_of_minor_owner", verified)
    r = send(client, lid, OWNER2, horse_ids=["bk-h1"])
    if guardians_on:
        assert r.status_code == 201, r.text
        assert r.json()["requested_as"] == "owner"
    else:
        assert r.status_code == 404
        assert db.provider_booking_requests.count_documents({}) == 0


def test_a_minor_does_not_ask(client, isolated_app_database, enabled, monkeypatch):
    seed(isolated_app_database)
    lid = ready(client)
    from core import provider_booking_requests as bk

    async def minor(db, user, barn_id):
        return user.get("id") == OWNER
    monkeypatch.setattr(bk, "stopped_as_a_minor", minor)
    assert send(client, lid).status_code == 403


# ---- what the listing must be ------------------------------------------------------------------------------------

def test_only_a_listing_shown_in_search_takes_requests(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "restricted"}})
    assert send(client, lid).status_code == 404
    assert client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).status_code == 404
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "withdrawn", "withdrawn": True}})
    assert send(client, lid).status_code == 404
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "listed", "withdrawn": False}})
    db.users.update_one({"id": VET}, {"$set": {"account_status": "deleted"}})
    assert send(client, lid).status_code == 404                                    # not a current provider
    db.users.update_one({"id": VET}, {"$set": {"account_status": "active"}})
    assert send(client, lid).status_code == 201
    assert send(client, "pls_unknown").status_code == 404
    # The same rule search uses: every listing search shows answers the form, and no other.
    shown = {i["listing_id"] for i in client.get("/api/directory/providers", headers=h(OWNER)).json()["items"]}
    assert shown == {lid}


def test_an_unpublished_listing_takes_no_requests(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    fields = {"display_name": {"value": "Draft Vet", "public": True}}
    client.put("/api/service-provider/directory/listing/draft", headers=h(VET3), json={"fields": fields})
    lid = db.provider_listings.find_one({"provider_user_id": VET3})["id"]
    assert open_bookings(client, VET3).status_code == 200
    assert send(client, lid).status_code == 404


@pytest.mark.parametrize("stored", [
    {"status": "verified", "expires_at": "2020-01-01T00:00:00+00:00"},   # expired, no grace period
    {"status": "suspended"},
    {"status": "revoked"}])
def test_an_adverse_credential_is_a_named_warning_not_a_refusal(client, isolated_app_database, enabled, stored):
    """Founder B-Q3, 22 Nov 2026 10:54:56Z: "B-Q3 yes, with a warning to the owner"."""
    db = seed(isolated_app_database)
    lid = ready(client)
    db.provider_credentials.insert_one({"id": "pcred_a", "provider_user_id": VET, "kind": "veterinary_license",
                                        "credential_label": "DVM", "jurisdiction": "KY", "created_at": later(days=-9),
                                        **stored})
    state = "expired" if stored.get("expires_at") else stored["status"]
    form = client.get(f"/api/directory/providers/{lid}/booking", headers=h(OWNER)).json()
    assert form["taking_requests"] is True and form["credentials"]["adverse"] is True
    assert form["credential_warning"] == [{"kind": "veterinary_license", "credential_label": "DVM",
                                           "jurisdiction": "KY", "status": state}]
    assert form["credential_warning_text"] == f"Warning: DVM (KY) reads {state}."
    r = send(client, lid)
    assert r.status_code == 201 and r.json()["credential_warning"][0]["status"] == state
    # the owner side hears the same warning when someone else sent
    send(client, lid, MANAGER, horse_ids=["bk-h1"])
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.share_asked"})
    # ... named by its kind: a stored notice holds nothing the provider typed (the lead, 24 Nov 2026, #1711)
    assert told and f"Warning: Veterinary licence (KY) reads {state}." in told["summary"]
    assert "DVM" not in told["summary"]


def test_a_provider_who_already_has_every_horse_gets_a_visit_request_instead(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    db.horse_provider_assignments.insert_one({"id": "bk-hpa-1", "horse_id": "bk-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    r = send(client, lid, horse_ids=["bk-h1"])
    assert r.status_code == 409 and "visit request" in r.json()["detail"]
    assert send(client, lid, horse_ids=["bk-h1", "bk-h2"]).status_code == 201     # one horse is new to them


# ---- the request's own shape -------------------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {"preferred_timing": {"mode": "day", "day": "2020-01-02"}},                    # in the past
    {"preferred_timing": {"mode": "sometime"}},
    {"respond_by": "2020-01-01T00:00:00+00:00"},
    {"respond_by": "2030-05-01T09:00:00"},                                          # no offset
    {"respond_by": "far"},
    {"horse_ids": []},
    {"custom_title": None, "service_id": None},
    {"details": None},                                                              # a custom request says what
    {"note": "x" * 2001},
    {"operation_id": "short"},
    {"horse_ids": [["bk-h1"]]},                                                     # not a list of ids
    {"horse_ids": [{"id": "bk-h1"}]}], ids=["past-timing", "bad-mode", "past-deadline", "naive-deadline", "far-deadline",
                                     "no-horses", "no-service", "no-details", "long-note", "short-operation",
                                     "nested-ids", "object-ids"])
def test_a_request_must_be_complete_and_real(client, isolated_app_database, enabled, over):
    seed(isolated_app_database)
    lid = ready(client)
    if over.get("respond_by") == "far":
        over = {"respond_by": later(days=31)}
    assert send(client, lid, **over).status_code == 422


def test_a_retry_under_the_same_operation_id_makes_one_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    first = send(client, lid, operation_id="op-booking-0001")
    assert first.status_code == 201 and first.json()["replayed"] is False
    again = send(client, lid, operation_id="op-booking-0001",
                 preferred_timing=first.json()["preferred_timing"], respond_by=first.json()["respond_by"])
    assert again.status_code == 201 and again.json()["replayed"] is True and again.json()["id"] == first.json()["id"]
    assert db.provider_booking_requests.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "provider_booking_request.created"}) == 1
    same = {"preferred_timing": first.json()["preferred_timing"], "respond_by": first.json()["respond_by"]}
    other = send(client, lid, operation_id="op-booking-0001", details="Something else entirely", **same)
    assert other.status_code == 409                                         # only the details differ
    assert send(client, lid, operation_id="op-booking-0001", category="rehab", **same).status_code == 409
    moved = send(client, lid, operation_id="op-booking-0001", preferred_timing=first.json()["preferred_timing"],
                 respond_by=later(days=9))                                 # only the deadline differs
    assert moved.status_code == 409
    assert db.provider_booking_requests.count_documents({}) == 1


def test_a_replay_shows_the_request_as_it_stands_now(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    first = send(client, lid, operation_id="op-booking-0002").json()
    db.users.update_one({"id": VET}, {"$set": {"account_status": "deleted"}})
    again = send(client, lid, operation_id="op-booking-0002", preferred_timing=first["preferred_timing"],
                 respond_by=first["respond_by"])
    assert again.status_code == 201 and again.json()["id"] == first["id"] and again.json()["replayed"] is True
    assert again.json()["status"] == "lapsed" and again.json()["lapsed_reason"] == "provider_unavailable"
    assert db.provider_booking_requests.count_documents({}) == 1


@pytest.mark.parametrize("category,code", [("vet", 201), ("rehab", 201), ("farrier", 422), ("body_worker", 422),
                                           ("other", 422), ("dentistry", 422)])
def test_a_named_category_is_one_the_listing_offers(client, isolated_app_database, enabled, category, code):
    seed(isolated_app_database)
    lid = ready(client)                                                     # a vet's listing
    assert send(client, lid, category=category).status_code == code


def test_one_requester_holds_a_few_open_requests_with_one_provider(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    lid = ready(client)
    from core import provider_booking_requests as bk
    for _ in range(bk.MAX_OPEN_PER_PROVIDER):
        assert send(client, lid).status_code == 201
    assert send(client, lid).status_code == 409


# ---- answering: decline, withdraw, expiry -----------------------------------------------------------------------

def test_the_provider_declines_with_a_reason_the_owner_reads(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    assert decline(client, rid, reason="  ").status_code == 422
    assert decline(client, rid, FARRIER).status_code == 404                        # not theirs
    r = decline(client, rid)
    assert r.status_code == 200 and r.json()["status"] == "declined"
    assert decline(client, rid).status_code == 409                                 # once
    seen = client.get(f"/api/me/booking-requests/{rid}", headers=h(OWNER)).json()
    assert seen["status"] == "declined" and seen["decision"]["reason"] == "Fully booked that week"
    assert "by" not in seen["decision"]
    assert db.audit_log.find_one({"action": "provider_booking_request.declined", "resource_id": rid})
    assert db.provider_visits.count_documents({}) == 0


def test_the_owner_withdraws_their_own_waiting_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER2)).status_code == 409
    r = client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER))
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 409
    assert decline(client, rid).status_code == 409
    assert db.audit_log.find_one({"action": "provider_booking_request.withdrawn", "resource_id": rid})


def test_an_unanswered_request_expires_at_its_deadline(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    from core import provider_booking_requests as bk
    rid = send(client, lid).json()["id"]
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"respond_by": later(minutes=-1)}})
    assert provider_list(client).json()["items"][0]["status"] == "expired"
    assert mine(client).json()["items"][0]["status"] == "expired"
    assert decline(client, rid).status_code == 409
    assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 409
    for _ in range(bk.MAX_OPEN_PER_PROVIDER):                                      # expired ones don't count
        assert send(client, lid).status_code == 201


# ---- FF-27-AC013: a standing lost before the next step ---------------------------------------------------------

def test_a_request_lapses_when_the_requester_no_longer_owns_a_horse_on_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, horse_ids=["bk-h1", "bk-h2"]).json()["id"]
    db.horses.update_one({"id": "bk-h2"}, {"$set": {"owner_id": OWNER2}})        # sold
    item = provider_list(client).json()["items"][0]
    assert item["status"] == "lapsed" and item["horse_names"] == ["Bella", "Comet"]   # history kept, not deleted
    assert decline(client, rid).status_code == 409
    seen = mine(client).json()["items"][0]
    assert seen["status"] == "lapsed" and seen["lapsed_reason"] == "requester_no_longer_owner_side"
    assert db.audit_log.count_documents({"action": "provider_booking_request.lapsed", "resource_id": rid}) == 1
    provider_list(client)
    assert db.audit_log.count_documents({"action": "provider_booking_request.lapsed", "resource_id": rid}) == 1


def test_a_lapse_stands_when_its_audit_row_cannot_be_written(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    db.horses.update_one({"id": "bk-h1"}, {"$set": {"owner_id": OWNER2}})        # sold
    from core import audit

    async def broken(**_kw):
        raise RuntimeError("audit store unavailable")
    monkeypatch.setattr(audit, "record", broken)
    r = provider_list(client)
    assert r.status_code == 200 and r.json()["items"][0]["status"] == "lapsed"
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "requester_no_longer_owner_side" and row["lapsed_at"]


def test_a_former_owner_cannot_withdraw_a_request_that_has_lapsed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    db.horses.update_one({"id": "bk-h1"}, {"$set": {"owner_id": OWNER2}})
    assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 409
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "lapsed"


def test_a_request_lapses_when_the_requester_is_no_longer_a_current_account(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
    assert provider_list(client).json()["items"][0]["status"] == "lapsed"
    assert db.provider_booking_requests.find_one({"id": rid})["lapsed_reason"] == "requester_not_current"


def test_a_request_lapses_when_a_horse_leaves_its_barn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    db.horses.update_one({"id": "bk-h1"}, {"$set": {"barn_id": OTHER}})
    assert client.get(f"/api/me/booking-requests/{rid}", headers=h(OWNER)).json()["status"] == "lapsed"


def test_a_request_lapses_when_the_provider_is_no_longer_a_current_provider(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    db.users.update_one({"id": VET}, {"$set": {"account_status": "deleted"}})
    seen = client.get(f"/api/me/booking-requests/{rid}", headers=h(OWNER)).json()
    assert seen["status"] == "lapsed" and seen["lapsed_reason"] == "provider_unavailable"   # not the account's state


# ---- sharing stays the owner side's choice: founder B-Q2, 22 Nov 2026 10:54:48Z ----------------------------------

def _grants(db, horse_id=None):
    query = {"grantee_user_id": VET, "status": "active", **({"horse_id": horse_id} if horse_id else {})}
    return list(db.horse_access_grants.find(query, {"_id": 0}))


def test_the_owner_side_may_share_the_care_records_as_it_sends(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    r = send(client, lid, horse_ids=["bk-h1", "bk-h2"], share_records=True)
    assert r.status_code == 201, r.text
    row = r.json()
    assert sorted(row["shared_horse_ids"]) == ["bk-h1", "bk-h2"] and row["availability"] == "unknown"
    assert sorted(g["horse_id"] for g in _grants(db)) == ["bk-h1", "bk-h2"]
    assert all(g["category"] == "provider" for g in _grants(db))
    assert provider_list(client).json()["items"][0]["shared_horse_count"] == 2
    counts = client.get("/api/service-provider/operating-center", headers=h(VET)).json()["counts"]
    assert counts["shared_horses"] == 2                                          # shared by the owner's choice
    assert db.provider_visits.count_documents({}) == 0                           # still nothing booked
    assert db.audit_log.find_one({"action": "provider_booking_request.shared", "resource_id": row["id"]})


def test_only_the_owner_side_shares(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    for uid in (MANAGER, TRAINER):
        refused = send(client, lid, uid, horse_ids=["bk-h1"], share_records=True)
        assert refused.status_code == 403 and "owner side" in refused.json()["detail"]
    assert db.provider_booking_requests.count_documents({}) == 0 and _grants(db) == []
    assert send(client, lid, share_records="yes").status_code == 422


def test_when_someone_else_sends_the_owner_side_is_asked_and_nothing_is_shared(client, isolated_app_database,
                                                                              enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1", "bk-h4"]).json()["id"]  # Bella (OWNER), Dancer (OWNER2)
    assert _grants(db) == []
    asked = {n["user_id"]: n for n in db.notifications.find({"event_type": "provider_booking_request.share_asked"})}
    assert set(asked) == {OWNER, OWNER2}
    assert asked[OWNER]["subject_horse_ids"] == ["bk-h1"] and "Bella" in asked[OWNER]["title"]
    assert "Dancer" not in asked[OWNER]["title"] and asked[OWNER]["link"] == f"/booking-requests/{rid}"
    # each owner side reads only its own horses on the request
    seen = client.get(f"/api/booking-requests/{rid}", headers=h(OWNER)).json()
    assert seen["horse_ids"] == ["bk-h1"] and seen["horse_names"] == ["Bella"] and seen["requested_as"] == "management"
    assert client.get(f"/api/booking-requests/{rid}", headers=h(RECORD)).status_code == 404
    assert client.get(f"/api/booking-requests/{rid}", headers=h(MANAGER)).json()["horse_ids"] == ["bk-h1", "bk-h4"]
    # the owner side shares its own horse, and only it
    shared = client.post(f"/api/booking-requests/{rid}/share", headers=h(OWNER))
    assert shared.status_code == 200, shared.text
    assert shared.json()["shared_horse_ids"] == ["bk-h1"]
    assert [g["horse_id"] for g in _grants(db)] == ["bk-h1"]
    again = client.post(f"/api/booking-requests/{rid}/share", headers=h(OWNER))
    assert again.status_code == 200 and [g["horse_id"] for g in _grants(db)] == ["bk-h1"]   # once
    assert client.post(f"/api/booking-requests/{rid}/share", headers=h(MANAGER)).status_code == 404
    assert client.post(f"/api/booking-requests/{rid}/share", headers=h(TRAINER)).status_code == 404
    assert provider_list(client).json()["items"][0]["shared_horse_count"] == 1
    assert db.audit_log.count_documents({"action": "provider_booking_request.shared", "resource_id": rid}) == 2


def test_the_owner_side_sending_itself_is_not_asked_again(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    send(client, lid, horse_ids=["bk-h1"])
    assert db.notifications.count_documents({"event_type": "provider_booking_request.share_asked"}) == 0


def test_nothing_is_shared_once_the_request_stops_waiting(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1"]).json()["id"]
    assert decline(client, rid).status_code == 200
    assert client.post(f"/api/booking-requests/{rid}/share", headers=h(OWNER)).status_code == 409
    assert _grants(db) == []


def test_a_managers_request_lapses_when_they_no_longer_manage_the_barn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1"]).json()["id"]
    db.users.update_one({"id": MANAGER}, {"$set": {"role": "groom"}})
    row = client.get(f"/api/me/booking-requests/{rid}", headers=h(MANAGER)).json()
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "requester_no_longer_stands"


def test_a_trainers_request_lapses_when_the_horse_leaves_their_program(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, TRAINER, horse_ids=["bk-h1"]).json()["id"]
    db.training_enrollments.update_one({"id": "bk-ten-bk-h1"}, {"$set": {"state": "ended", "ended_from_state": "accepted",
                                                                          "effective_to": "2021-01-01"}})
    assert provider_list(client).json()["items"][0]["status"] == "lapsed"
    assert db.provider_booking_requests.find_one({"id": rid})["lapsed_reason"] == "requester_no_longer_stands"
