"""FF-46-R009 part A: provider dormancy after 365 quiet days (core/provider_dormancy.py), behind
PROVIDER_FEATURES=dormancy. Founder decision 27 Oct 2026, B17. Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core import privileged_session
from core.auth import create_token

BARN = "do-barn"
VET, BUSY, OWNER, KID, STRANGER = "do-vet", "do-busy", "do-owner", "do-kid", "do-stranger"
GUARD, PAYER = "do-guard", "do-payer"
ROLES = {VET: "veterinarian", BUSY: "farrier", OWNER: "horse_owner", KID: "horse_owner",
         STRANGER: "horse_owner", "do-staff": "admin", GUARD: "parent", PAYER: "parent"}
MINE = "/api/me/dormant-providers"
RUN = "/api/admin/provider-dormancy/run"


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "dormancy")
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True, "created_at": ago(800),
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor"} if uid == KID else {}),
                             **({"platform_role": "platform_admin"} if uid == "do-staff" else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([{"id": "do-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "do-h2", "barn_id": BARN, "name": "Duke", "owner_id": OWNER},
                           {"id": "do-h3", "barn_id": BARN, "name": "Pip", "owner_id": KID},
                           {"id": "do-h4", "barn_id": BARN, "name": "Rex", "owner_id": STRANGER}])
    # The vet's last sign-in was 400 days ago; the farrier signed in last week.
    db.refresh_tokens.insert_many([{"id": "rt1", "user_id": VET, "token_hash": "a", "created_at": ago(400)},
                                   {"id": "rt2", "user_id": BUSY, "token_hash": "b", "created_at": ago(7)}])
    db.horse_access_grants.insert_many([
        {"id": "do-g1", "barn_id": BARN, "horse_id": "do-h1", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
         "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": ago(500), "created_at": ago(500)},
        {"id": "do-g3", "barn_id": BARN, "horse_id": "do-h3", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": VET, "granted_by_user_id": KID, "granted_by_role": "owner", "status": "active",
         "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": ago(500), "created_at": ago(500)},
        {"id": "do-g4", "barn_id": BARN, "horse_id": "do-h1", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": BUSY, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
         "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": ago(500), "created_at": ago(500)}])
    db.horse_provider_assignments.insert_many([
        {"id": "do-a2", "horse_id": "do-h2", "barn_id": BARN, "provider_user_id": VET, "status": "active"},
        # A practice-level row naming the vet among several is section D's (G8): never ended here.
        {"id": "do-a5", "horse_id": "do-h2", "barn_id": BARN, "provider_user_ids": [VET, BUSY], "status": "active"}])
    db.provider_listings.insert_one({"id": "pls_do", "provider_user_id": VET, "category": "vet", "state": "listed",
                                     "published_version_id": "plv_do1", "public_fields": {}, "sort_key": "do-vet",
                                     "restrictions": [], "withdrawn": False, "revision": 1, "created_at": ago(500)})
    db.provider_listing_versions.insert_many([
        {"id": "plv_do1", "listing_id": "pls_do", "provider_user_id": VET, "number": 1, "fields": {},
         "status": "published", "created_at": ago(500)},
        {"id": "plv_do2", "listing_id": "pls_do", "provider_user_id": VET, "number": 2, "fields": {},
         "status": "draft", "created_at": ago(450)}])
    db.service_openings.insert_one({"id": "sopen_do", "barn_id": BARN, "service": "other", "label": "Clinic",
                                    "capacity": 2, "status": "open", "created_by": VET, "created_at": ago(450)})
    return db


def run(client):
    out = client.post(RUN, headers=h("do-staff"))
    assert out.status_code == 200, out.text
    return out.json()


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.get(MINE, headers=h(OWNER)).status_code == 404
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER)).status_code == 404
    assert client.post(RUN, headers=h("do-staff")).status_code == 404


def test_only_platform_staff_run_the_pass(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert client.post(RUN, headers=h(OWNER)).status_code == 403


def test_a_year_quiet_withdraws_the_listing_closes_openings_and_tells_adult_owners(client, isolated_app_database,
                                                                                 enabled):
    db = seed(isolated_app_database)
    assert run(client) == {"entered": 1, "ended": 0, "owners_told": 1, "error": 0}
    row = db.provider_dormancy.find_one({"provider_user_id": VET})
    assert row["status"] == "dormant" and row["effects_done"] and row["listing_withdrawn"]
    assert row["horse_ids"] == ["do-h1", "do-h2", "do-h3"]
    assert row["notified_owner_ids"] == [OWNER]              # the minor owner is not told
    listing = db.provider_listings.find_one({"id": "pls_do"})
    assert listing["withdrawn"] and listing["state"] == "withdrawn" and listing["withdrawn_reason"] == "provider_dormant"
    versions = {v["id"]: v["status"] for v in db.provider_listing_versions.find({"listing_id": "pls_do"})}
    assert versions == {"plv_do1": "published", "plv_do2": "withdrawn"}   # every version kept
    opening = db.service_openings.find_one({"id": "sopen_do"})
    assert opening["status"] == "closed" and opening["closed_reason"] == "provider_dormant"
    notes = list(db.notifications.find({"event_type": "provider_dormancy.owner_notice"}))
    assert [(n["user_id"], n["subject_horse_ids"]) for n in notes] == [(OWNER, ["do-h1", "do-h2"])]
    assert "Bella, Duke" in notes[0]["summary"]
    # Nothing is revoked by the pass.
    assert db.horse_access_grants.count_documents({"grantee_user_id": VET, "status": "active"}) == 2
    assert db.horse_provider_assignments.count_documents({"status": "active"}) == 2
    # A second pass changes nothing and tells nobody again.
    assert run(client) == {"entered": 0, "ended": 0, "owners_told": 0, "error": 0}
    assert db.provider_dormancy.count_documents({}) == 1
    assert db.notifications.count_documents({"event_type": "provider_dormancy.owner_notice"}) == 1


@pytest.mark.parametrize("collection,field", [
    ("refresh_tokens", "user_id"), ("provider_visits", "provider_user_id"),
    ("provider_visit_notes", "provider_user_id"), ("provider_invoices", "provider_user_id"),
    ("messages", "from_user_id")])
def test_any_recorded_activity_in_the_year_keeps_a_provider_out_of_dormancy(client, isolated_app_database, enabled,
                                                                           collection, field):
    db = seed(isolated_app_database)
    db[collection].insert_one({"id": f"x-{collection}", field: VET, "created_at": ago(300)})
    assert run(client)["entered"] == 0
    assert db.provider_dormancy.count_documents({}) == 0
    assert not db.provider_listings.find_one({"id": "pls_do"})["withdrawn"]


def test_activity_stored_as_a_date_counts_too(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.messages.insert_one({"id": "m-date", "from_user_id": VET,
                            "created_at": datetime.now(timezone.utc) - timedelta(days=30)})
    assert run(client)["entered"] == 0


def test_an_account_younger_than_a_year_is_never_dormant(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": {"created_at": ago(100)}})
    assert run(client)["entered"] == 0


def test_the_owner_sees_the_dormant_provider_on_their_horses_only(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    items = client.get(MINE, headers=h(OWNER)).json()["items"]
    assert [(i["provider_user_id"], [(x["horse_name"], x["grants"]) for x in i["horses"]]) for i in items] == [
        (VET, [("Bella", 1), ("Duke", 1)])]
    assert client.get(MINE, headers=h(STRANGER)).json()["items"] == []
    assert client.get(MINE, headers=h(KID)).json()["items"] == []        # adults only
    assert db.provider_dormancy.count_documents({"provider_user_id": BUSY}) == 0


def test_one_horses_read_shows_the_provider_with_every_horse_one_step_ends(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    run(client)
    [item] = client.get(MINE, headers=h(OWNER), params={"horse_id": "do-h1"}).json()["items"]
    assert item["provider_user_id"] == VET
    assert [row["horse_name"] for row in item["horses"]] == ["Bella", "Duke"]     # the one step ends both
    assert client.get(MINE, headers=h(OWNER), params={"horse_id": "do-h4"}).json() == {"items": []}   # not on this horse
    assert client.get(MINE, headers=h(STRANGER), params={"horse_id": "do-h1"}).json() == {"items": []}   # not theirs to decide
    assert client.get(MINE, headers=h(OWNER), params={"horse_id": ""}).json() == {"items": []}   # no horse, not every horse


def test_a_horse_the_provider_no_longer_holds_doesnt_show_them(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.horse_access_grants.update_one({"id": "do-g1"}, {"$set": {"status": "revoked"}})
    assert client.get(MINE, headers=h(OWNER), params={"horse_id": "do-h1"}).json() == {"items": []}
    assert [i["provider_user_id"] for i in client.get(MINE, headers=h(OWNER), params={"horse_id": "do-h2"}).json()["items"]] == [VET]


def test_access_given_while_away_shows_on_that_horse_and_only_their_own_counts(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.horses.insert_one({"id": "do-h5", "barn_id": BARN, "name": "Zed", "owner_id": OWNER})
    db.horse_provider_assignments.insert_one({"id": "do-a6", "horse_id": "do-h5", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active"})
    db.horses.insert_many([{"id": f"do-h{n}", "barn_id": BARN, "name": name, "owner_id": OWNER}
                           for n, name in ((6, "Ada"), (7, "Bo"), (8, "Cy"))])
    db.horse_access_grants.insert_many([
        {"id": "do-g6", "barn_id": BARN, "horse_id": "do-h6", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
         "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": ago(10), "created_at": ago(10)},
        # Still marked active, but its end has passed: not access, so not offered.
        {"id": "do-g8", "barn_id": BARN, "horse_id": "do-h8", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
         "scope": ["read"], "redactions": [], "ends_at": ago(1), "starts_at": ago(10), "created_at": ago(10)}])
    # A practice row naming them among others isn't their own access, so this step doesn't end it.
    db.horse_provider_assignments.insert_one({"id": "do-a7", "horse_id": "do-h7", "barn_id": BARN,
                                              "provider_user_ids": [VET, BUSY], "status": "active"})
    for horse in ("do-h5", "do-h6"):   # an assignment row, and a ledger grant
        [item] = client.get(MINE, headers=h(OWNER), params={"horse_id": horse}).json()["items"]
        assert item["provider_user_id"] == VET
        assert [row["horse_name"] for row in item["horses"]] == ["Bella", "Duke", "Zed", "Ada"]
    for horse in ("do-h7", "do-h8"):
        assert client.get(MINE, headers=h(OWNER), params={"horse_id": horse}).json() == {"items": []}


def test_on_a_minors_horse_page_the_guardian_decides_and_the_minor_sees_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    run(client)
    [item] = client.get(MINE, headers=h(GUARD), params={"horse_id": "do-h3"}).json()["items"]
    assert [(row["horse_id"], row["for_user_id"]) for row in item["horses"]] == [("do-h3", KID)]
    assert client.get(MINE, headers=h(GUARD), params={"horse_id": "do-h1"}).json() == {"items": []}   # not theirs
    for uid in (KID, PAYER):
        assert client.get(MINE, headers=h(uid), params={"horse_id": "do-h3"}).json() == {"items": []}


def test_the_notice_opens_the_first_horses_page(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    notice = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_dormancy.owner_notice"})
    assert notice["link"] == "/owner/horses/do-h1#provider-dormant" and notice["subject_horse_ids"] == ["do-h1", "do-h2"]


def test_a_notice_sent_earlier_opens_the_horses_page_for_an_owner():
    from core.notification_links import link_for
    sent = {"event_type": "provider_dormancy.owner_notice", "link": "/providers/dormant", "link_label": "Review",
            "subject_horse_ids": ["do-h1", "do-h2"]}
    target = ("/owner/horses/do-h1#provider-dormant", "Review")
    assert link_for(sent, {"role": "horse_owner"}) == target and link_for(sent, {"role": "parent"}) == target
    assert link_for(sent, {"role": "trainer"}) == ("/providers/dormant", "Review")      # left as sent: not a role that opens an owner's horse page


def test_a_welcome_back_sent_earlier_links_to_the_dashboard_on_the_bell():
    from core.notification_links import with_link
    sent = {"event_type": "provider_dormancy.ended", "link": "/service-provider/listing", "link_label": "Review"}
    assert with_link(sent, {"role": "veterinarian"})["link"] == "/dashboard/service-provider"


def test_one_step_revoke_ends_the_providers_own_grants_on_the_owners_horses(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER))
    assert out.status_code == 200, out.text
    assert out.json() == {"provider_user_id": VET, "horse_ids": ["do-h1", "do-h2"], "ledger_grants_ended": 1,
                          "assignments_ended": 1, "assignment_ids": ["do-a2"], "on_behalf_of": {}}
    g1 = db.horse_access_grants.find_one({"id": "do-g1"})
    assert g1["status"] == "revoked" and g1["revoke_reason"] == "owner_revoked_dormant_provider"
    assert g1["revoked_by_user_id"] == OWNER
    a2 = db.horse_provider_assignments.find_one({"id": "do-a2"})
    assert a2["status"] == "revoked" and a2["revoked_by_user_id"] == OWNER
    # Untouched: the minor owner's horse, the other provider's grant, the practice-level row.
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "active"
    assert db.horse_access_grants.find_one({"id": "do-g4"})["status"] == "active"
    assert db.horse_provider_assignments.find_one({"id": "do-a5"})["status"] == "active"
    assert db.audit_log.count_documents({"action": "provider_dormancy.owner_revoked"}) == 1
    # Done: the provider no longer shows, and a second revoke finds nothing.
    assert client.get(MINE, headers=h(OWNER)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER)).status_code == 404


def test_nobody_revokes_for_a_provider_who_is_not_dormant(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    run(client)
    assert client.post(f"{MINE}/{BUSY}/revoke", headers=h(OWNER)).status_code == 404
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(STRANGER)).status_code == 404


def test_coming_back_ends_dormancy_and_the_listing_waits_for_review(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.refresh_tokens.insert_one({"id": "rt3", "user_id": VET, "token_hash": "c", "created_at": ago(0)})
    assert run(client)["ended"] == 1
    row = db.provider_dormancy.find_one({"provider_user_id": VET})
    assert row["status"] == "ended" and row["end_reason"] == "activity" and row["dormant_key"] is None
    welcome = db.notifications.find_one({"event_type": "provider_dormancy.ended"})
    assert welcome["user_id"] == VET
    assert db.provider_listings.find_one({"id": "pls_do"})["withdrawn"]   # back only through submit and review
    assert client.get(MINE, headers=h(OWNER)).json()["items"] == []


def test_the_welcome_back_notice_links_to_the_dashboard(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.refresh_tokens.insert_one({"id": "rt9", "user_id": VET, "token_hash": "z", "created_at": ago(0)})
    run(client)
    welcome = db.notifications.find_one({"user_id": VET, "event_type": "provider_dormancy.ended"})
    assert (welcome["link"], welcome["link_label"]) == ("/dashboard/service-provider", "Open")
    # It says only what happened: no screen resubmits a listing yet.
    assert "Submit" not in welcome["summary"]


def test_an_ended_account_ends_its_dormancy_without_a_welcome(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.users.update_one({"id": VET}, {"$set": {"account_status": "deleted"}})
    assert run(client)["ended"] == 1
    assert db.provider_dormancy.find_one({"provider_user_id": VET})["end_reason"] == "account_not_current"
    assert db.notifications.count_documents({"event_type": "provider_dormancy.ended"}) == 0


def test_a_provider_can_go_dormant_again_after_coming_back(client, isolated_app_database, enabled):
    from core import provider_dormancy as pd
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    db = seed(isolated_app_database)
    run(client)
    db.refresh_tokens.insert_one({"id": "rt3", "user_id": VET, "token_hash": "c", "created_at": ago(0)})
    run(client)

    async def later():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await pd.run_pass(motor[db.name], now=datetime.now(timezone.utc) + timedelta(days=400))
        finally:
            motor.close()
    assert asyncio.run(later())["entered"] == 2          # the vet again, and the farrier now quiet too
    assert db.provider_dormancy.count_documents({"provider_user_id": VET}) == 2


def _with_motor(db, coro_fn):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await coro_fn(motor[db.name])
        finally:
            motor.close()
    return asyncio.run(go())


def test_overlapping_effect_runs_tell_each_owner_once(client, isolated_app_database, enabled):
    import asyncio
    from core import provider_dormancy as pd
    db = seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    vet = db.users.find_one({"id": VET}, {"_id": 0})

    async def both(mdb):
        row = await pd._enter(mdb, vet, now)
        return await asyncio.gather(pd._apply_effects(mdb, row, now), pd._apply_effects(mdb, row, now))
    assert sorted(_with_motor(db, both)) == [0, 1]
    assert db.notifications.count_documents({"event_type": "provider_dormancy.owner_notice"}) == 1


def test_an_interrupted_entry_is_finished_without_telling_anyone_twice(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_dormancy.insert_one({"id": "pdo_x", "provider_user_id": VET, "provider_name": "Vet",
                                     "status": "dormant", "dormant_key": VET, "entered_at": ago(1),
                                     "listing_withdrawn": False, "closed_opening_ids": [],
                                     "notified_owner_ids": [OWNER], "horse_ids": [], "effects_done": False})
    out = run(client)
    assert out["entered"] == 0 and out["owners_told"] == 0
    row = db.provider_dormancy.find_one({"id": "pdo_x"})
    assert row["effects_done"] and row["listing_withdrawn"]
    assert db.notifications.count_documents({"event_type": "provider_dormancy.owner_notice"}) == 0


def test_a_provider_who_is_back_is_not_offered_before_the_next_pass(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    run(client)
    db.refresh_tokens.insert_one({"id": "rt3", "user_id": VET, "token_hash": "c", "created_at": ago(0)})
    assert client.get(MINE, headers=h(OWNER)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g1"})["status"] == "active"


def test_a_recent_last_login_keeps_a_provider_out_of_dormancy(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": VET}, {"$set": {"last_login_at": ago(20)}})
    assert run(client)["entered"] == 0


def test_an_owner_whose_account_ended_is_not_told(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "deleted"}})
    assert run(client)["owners_told"] == 0
    assert db.provider_dormancy.find_one({"provider_user_id": VET})["notified_owner_ids"] == []


def test_an_assignment_through_someone_elses_catalogue_entry_is_left_alone(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.service_providers.insert_many([
        {"id": "sp-vet", "barn_id": BARN, "provider_user_id": VET, "name": "Vet", "status": "active"},
        # Legacy entries linked only by user_id or by the vet's own email are the vet's too.
        {"id": "sp-legacy", "barn_id": BARN, "user_id": VET, "name": "Vet (old)", "status": "active"},
        {"id": "sp-mail", "barn_id": BARN, "email": "DO-VET@example.invalid", "name": "Vet (mail)",
         "status": "active"},
        {"id": "sp-clinic", "barn_id": BARN, "provider_user_id": BUSY, "name": "Clinic", "status": "active"},
        # Linked to the vet and also to a colleague: shared, so section D's.
        {"id": "sp-shared", "barn_id": BARN, "provider_user_id": VET, "linked_user_id": BUSY, "name": "Shared",
         "status": "active"},
        {"id": "sp-shared-mail", "barn_id": BARN, "provider_user_id": VET, "email": "do-busy@example.invalid",
         "name": "Shared mail", "status": "active"}])
    db.horse_provider_assignments.update_one({"id": "do-a2"}, {"$set": {"provider_id": "sp-vet"}})
    for aid, entry in (("do-a6", "sp-clinic"), ("do-a7", "sp-legacy"), ("do-a8", "sp-mail"),
                       ("do-a9", "sp-shared"), ("do-a10", "sp-shared-mail")):
        db.horse_provider_assignments.insert_one({"id": aid, "horse_id": "do-h2", "barn_id": BARN,
                                                  "provider_user_id": VET, "provider_id": entry, "status": "active"})
    run(client)
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER)).json()
    assert sorted(out["assignment_ids"]) == ["do-a2", "do-a7", "do-a8"]     # the vet's own entries only
    for aid in ("do-a6", "do-a9", "do-a10"):
        assert db.horse_provider_assignments.find_one({"id": aid})["status"] == "active"


def guardianship(db):
    """The kid's verified guardian (an active guardian link), and an adult with only a paying-account link."""
    db.users.update_one({"id": KID}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_do"}})
    db.student_profiles.insert_one({"id": "s_do", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_do", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_do", "status": "active", "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    db.riders.insert_one({"id": "r_do", "barn_id": BARN, "student_profile_id": "s_do", "account_user_id": PAYER,
                          "minor_status": "minor_13_to_17"})


def test_a_minor_owners_verified_guardian_is_told_and_revokes_for_them(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    assert run(client)["owners_told"] == 2
    told = {n["user_id"]: n for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert sorted(told) == [GUARD, OWNER]                               # never the minor, never the payer
    assert told[GUARD]["subject_horse_ids"] == ["do-h3"] and "Pip (Do-Kid's)" in told[GUARD]["summary"]
    items = client.get(MINE, headers=h(GUARD)).json()["items"]
    assert [(i["provider_user_id"], [(x["horse_id"], x["for_user_id"]) for x in i["horses"]]) for i in items] == [
        (VET, [("do-h3", KID)])]
    # The minor and an adult with only an account link are refused.
    for uid in (KID, PAYER):
        assert client.get(MINE, headers=h(uid)).json()["items"] == []
        assert client.post(f"{MINE}/{VET}/revoke", headers=h(uid)).status_code == 404
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD))
    assert out.status_code == 200, out.text
    assert out.json()["horse_ids"] == ["do-h3"] and out.json()["on_behalf_of"] == {"do-h3": KID}
    g3 = db.horse_access_grants.find_one({"id": "do-g3"})
    assert g3["status"] == "revoked" and g3["revoke_reason"] == "guardian_revoked_dormant_provider"
    assert g3["revoked_by_user_id"] == GUARD
    # The adult owner's horses are theirs to decide: the guardian's revoke left them alone.
    assert db.horse_access_grants.find_one({"id": "do-g1"})["status"] == "active"
    audit = db.audit_log.find_one({"action": "provider_dormancy.owner_revoked"})
    assert audit["metadata"]["on_behalf_of"] == {"do-h3": KID}


def test_an_ended_guardian_link_gives_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    db.guardian_links.update_one({"id": "gl_do"}, {"$set": {"status": "revoked"}})
    run(client)
    assert db.notifications.count_documents({"user_id": GUARD}) == 0
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404


@pytest.mark.parametrize("change", [{"suspended_at": "2026-10-01T00:00:00+00:00"}, {"disputed": True},
                                    {"expires_at": "2026-10-01T00:00:00+00:00"}, {"restricted_scopes": ["COMMUNICATION"]},
                                    {"authority_scopes": []}], ids=["suspended", "disputed", "expired", "restricted", "no_scopes"])
def test_a_guardian_whose_link_does_not_stand_decides_nothing(client, isolated_app_database, enabled, change):
    """An active link is not enough (lead, 1 Nov 2026): the decider's link must also stand, as Care's owner side reads it."""
    db = seed(isolated_app_database)
    guardianship(db)
    db.guardian_links.update_one({"id": "gl_do"}, {"$set": change})
    run(client)
    assert db.notifications.count_documents({"user_id": GUARD}) == 0
    assert client.get(MINE, headers=h(GUARD)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "active"


def test_a_guardian_on_a_link_narrowed_to_leave_out_access_ends_nothing(client, isolated_app_database, enabled):
    # Lead, 4 Nov 2026: withdrawing follows giving. The link still stands, so they may still be told.
    db = seed(isolated_app_database)
    guardianship(db)
    db.guardian_links.update_one({"id": "gl_do"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    run(client)
    assert client.get(MINE, headers=h(GUARD)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "active"


def test_a_guardian_the_owner_removed_ends_nothing(client, isolated_app_database, enabled):
    # FD-27: ending access is an access decision, and a guardian isn't an owner, so the removal reaches them.
    db = seed(isolated_app_database)
    guardianship(db)
    db.horses.update_many({}, {"$set": {"removed_custodian_user_ids": [GUARD]}})
    run(client)
    assert client.get(MINE, headers=h(GUARD)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "active"


def test_a_disputed_duplicate_link_row_leaves_the_guardian_no_say(client, isolated_app_database, enabled):
    """A clean row beside a disputed one does not make a decider (lead, 1 Nov 2026: fail closed per pair)."""
    db = seed(isolated_app_database)
    guardianship(db)
    db.guardian_links.insert_one({"id": "gl_do_2", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_do", "status": "active", "disputed": True,
                                  "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    run(client)
    assert db.notifications.count_documents({"user_id": GUARD}) == 0
    assert client.get(MINE, headers=h(GUARD)).json()["items"] == []
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404


@pytest.mark.parametrize("case", ["withheld", "ended_account"])
def test_a_withheld_or_ended_guardian_gets_nothing(client, isolated_app_database, enabled, case):
    db = seed(isolated_app_database)
    guardianship(db)
    if case == "withheld":   # the subject of an open protected report naming the minor is not their guardian here
        db.safeguarding_reports.insert_one({"id": "sr_do", "student_profile_id": "s_do", "status": "open",
                                            "guardian_notice_exception": True, "about_user_id": GUARD})
    else:
        db.users.update_one({"id": GUARD}, {"$set": {"account_status": "deleted"}})
    run(client)
    assert db.notifications.count_documents({"user_id": GUARD}) == 0
    if case == "withheld":
        assert client.get(MINE, headers=h(GUARD)).json()["items"] == []
        assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "active"


def test_a_guardian_of_one_minor_cannot_act_on_another_minors_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    # A second minor owns Rex; the guardian's link is only to the first.
    db.users.update_one({"id": STRANGER}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_do2"}})
    db.student_profiles.insert_one({"id": "s_do2", "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "user_id": STRANGER})
    db.horse_access_grants.insert_one({
        "id": "do-g5", "barn_id": BARN, "horse_id": "do-h4", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": STRANGER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": ago(500), "created_at": ago(500)})
    run(client)
    items = client.get(MINE, headers=h(GUARD)).json()["items"]
    assert [x["horse_id"] for i in items for x in i["horses"]] == ["do-h3"]
    client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD))
    assert db.horse_access_grants.find_one({"id": "do-g5"})["status"] == "active"


def test_a_minor_who_owns_through_an_owner_record_is_decided_for_by_their_guardian(client, isolated_app_database,
                                                                                 enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    # Pip's owner field names an owner record, not the minor's account; the record's own person is the minor,
    # and its account link (the payer) is not an owner.
    db.owners.insert_one({"id": "own-kid", "barn_id": BARN, "name": "Kid's record", "user_id": KID,
                          "account_user_id": PAYER})
    db.horses.update_one({"id": "do-h3"}, {"$set": {"owner_id": "own-kid"}})
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER, GUARD}                                   # not the minor, the payer or the record id
    assert [x["for_user_id"] for i in client.get(MINE, headers=h(GUARD)).json()["items"] for x in i["horses"]] == [KID]
    for uid in (KID, PAYER):
        assert client.get(MINE, headers=h(uid)).json()["items"] == []
        assert client.post(f"{MINE}/{VET}/revoke", headers=h(uid)).status_code == 404
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).json()
    assert out["on_behalf_of"] == {"do-h3": KID}
    assert db.horse_access_grants.find_one({"id": "do-g3"})["status"] == "revoked"


@pytest.mark.parametrize("link", ["user_id", "owner_user_id", "linked_user_id", "user_ids", "account_user_id"])
def test_an_adult_who_owns_through_an_owner_record_decides(client, isolated_app_database, enabled, link):
    # Every link on an adult's record counts, the account link too, as Care's speaks_for_horse reads it.
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-adult", "barn_id": BARN, "name": "Owner's record",
                          link: [OWNER] if link == "user_ids" else OWNER})
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": "own-adult"}})
    run(client)
    assert {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})} == {OWNER}
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(OWNER)).json()
    assert out["horse_ids"] == ["do-h1", "do-h2"]


def test_an_adults_account_holder_decides_beside_the_records_own_person(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-adult", "barn_id": BARN, "name": "Owner's record", "user_id": OWNER,
                          "account_user_id": STRANGER})
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": "own-adult"}})
    db.horse_access_grants.update_one({"id": "do-g4"}, {"$set": {"horse_id": "do-h4"}})   # keep do-h1 to the vet
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER, STRANGER}
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(STRANGER))
    assert out.status_code == 200 and out.json()["horse_ids"] == ["do-h1"]            # only the record's horse
    assert db.horse_access_grants.find_one({"id": "do-g1"})["status"] == "revoked"
    assert db.horse_provider_assignments.find_one({"id": "do-a2"})["status"] == "active"   # Duke is OWNER's alone


def test_an_owner_record_left_in_the_barn_the_horse_moved_from_still_names_its_owner(client, isolated_app_database,
                                                                                    enabled):
    # Horse moves do not re-home owner records: the record the horse names counts wherever it was written
    # (as Care's speaks_for_horse, #812), so a minor owning that way is still decided for by their guardian.
    db = seed(isolated_app_database)
    guardianship(db)
    db.owners.insert_one({"id": "own-kid", "barn_id": "do-other-barn", "name": "Before the move", "user_id": KID})
    db.horses.update_one({"id": "do-h3"}, {"$set": {"owner_id": "own-kid"}})
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER, GUARD}                # not the minor or the record id itself
    out = client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).json()
    assert out["on_behalf_of"] == {"do-h3": KID}


def test_an_owner_record_the_horse_does_not_name_counts_for_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    # A record linking the minor, in another barn, that no horse here names: no say over do-h3.
    db.owners.insert_one({"id": "own-elsewhere", "barn_id": "do-other-barn", "name": "Elsewhere", "user_id": KID})
    db.horses.update_one({"id": "do-h3"}, {"$set": {"owner_id": "own-gone"}})
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER}
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD)).status_code == 404


def test_a_minor_account_holder_on_an_adults_record_gives_their_guardian_no_say(client, isolated_app_database,
                                                                               enabled):
    db = seed(isolated_app_database)
    guardianship(db)
    db.owners.insert_one({"id": "own-adult", "barn_id": BARN, "name": "Owner's record", "user_id": OWNER,
                          "account_user_id": KID})
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": "own-adult"}})
    db.horse_access_grants.delete_one({"id": "do-g3"})        # the guardian's own minor's horse is out of the way
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER}
    for uid in (GUARD, KID):
        assert client.get(MINE, headers=h(uid)).json()["items"] == []
        assert client.post(f"{MINE}/{VET}/revoke", headers=h(uid)).status_code == 404
    assert db.horse_access_grants.find_one({"id": "do-g1"})["status"] == "active"


def test_a_mixed_record_is_a_minors_record(client, isolated_app_database, enabled):
    # An adult and a minor on one record: the adult decides, the minor's guardian decides for the minor, and the
    # record's account holder does not count (it is a minor's record), as Care reads it.
    db = seed(isolated_app_database)
    guardianship(db)
    db.owners.insert_one({"id": "own-mixed", "barn_id": BARN, "name": "Shared record", "user_ids": [OWNER, KID],
                          "account_user_id": STRANGER})
    db.horses.update_one({"id": "do-h1"}, {"$set": {"owner_id": "own-mixed"}})
    db.horse_access_grants.delete_one({"id": "do-g3"})
    run(client)
    told = {n["user_id"] for n in db.notifications.find({"event_type": "provider_dormancy.owner_notice"})}
    assert told == {OWNER, GUARD}
    assert client.post(f"{MINE}/{VET}/revoke", headers=h(STRANGER)).status_code == 404
    assert [x["for_user_id"] for i in client.get(MINE, headers=h(GUARD)).json()["items"] for x in i["horses"]] == [KID]
