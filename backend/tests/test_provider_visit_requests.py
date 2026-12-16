"""FF-26-R003 service-visit requests with preferred timing and a response deadline
(core/provider_visit_requests.py, routes/provider_visit_requests.py) behind
PROVIDER_FEATURES=visit_requests; accepting plans through provider_visits.
Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core import provider_visit_requests as vr
from core import provider_visits as pv
from core.auth import create_token

BARN, OTHER = "vq-barn", "vq-barn-2"
VET, FARRIER, OWNER1, OWNER2 = "vq-vet", "vq-farrier", "vq-owner-1", "vq-owner-2"
MANAGER, OUTSIDER = "vq-manager", "vq-outsider"
ROLES = {VET: ("veterinarian", BARN), FARRIER: ("farrier", BARN), OWNER1: ("horse_owner", BARN),
         OWNER2: ("horse_owner", BARN), MANAGER: ("barn_manager", BARN), OUTSIDER: ("barn_manager", OTHER)}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")


def h(uid):
    role, barn = ROLES[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Request Barn", "status": "active", "timezone": "America/Los_Angeles"},
                          {"id": OTHER, "name": "Other Barn", "status": "active"}])
    for uid, (role, barn) in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.subscriptions.insert_one({"id": "vq-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_many([{"id": "vq-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER1},
                           {"id": "vq-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER2},
                           {"id": "vq-h3", "barn_id": OTHER, "name": "Far", "owner_id": "someone-else"}])
    db.horse_provider_assignments.insert_many([
        {"id": f"vq-hpa-{x}", "horse_id": x, "barn_id": b, "provider_user_id": VET, "status": "active",
         "category": "vet"} for x, b in (("vq-h1", BARN), ("vq-h2", BARN), ("vq-h3", OTHER))])
    return db


def later(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


def ask(client, uid=OWNER1, horses=("vq-h1",), **over):
    body = {"provider_user_id": VET, "horse_ids": list(horses), "category": "vet", "service": "Spring vaccinations",
            "preferred_timing": {"mode": "window", "window_start": later(days=5), "window_end": later(days=5, hours=4)},
            "respond_by": later(days=3), **over}
    return client.post("/api/provider-visit-requests", headers=h(uid), json=body)


def accept(client, rid, uid=VET, **body):
    return client.post(f"/api/service-provider/visit-requests/{rid}/accept", headers=h(uid), json=body or None)


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    seed(isolated_app_database)
    assert ask(client).status_code == 404
    assert client.get("/api/me/provider-visit-requests", headers=h(OWNER1)).status_code == 404
    assert client.get("/api/service-provider/visit-requests", headers=h(VET)).status_code == 404
    assert accept(client, "pvr_x").status_code == 404


def test_an_owner_asks_with_timing_and_a_deadline_and_the_provider_sees_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = ask(client)
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["status"] == "open" and row["preferred_timing"]["mode"] == "window" and row["visit_id"] is None
    assert db.notifications.find_one({"user_id": VET, "event_type": "provider_visit_request.created"})
    assert [i["id"] for i in client.get("/api/service-provider/visit-requests", headers=h(VET)).json()["items"]] \
        == [row["id"]]
    assert [i["id"] for i in client.get("/api/me/provider-visit-requests", headers=h(OWNER1)).json()["items"]] \
        == [row["id"]]
    assert client.get("/api/service-provider/visit-requests", headers=h(FARRIER)).json()["items"] == []
    assert db.provider_visits.count_documents({}) == 0                        # nothing is booked by a request


def test_only_the_owner_or_the_horses_barn_management_asks(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert ask(client, OWNER1, horses=("vq-h2",)).status_code == 404          # someone else's horse
    assert ask(client, OUTSIDER, horses=("vq-h1",)).status_code == 404        # management of another barn
    assert ask(client, MANAGER, horses=("vq-h1", "vq-h2")).status_code == 201
    assert ask(client, VET, horses=("vq-h1",)).status_code == 403             # a provider plans directly


def test_a_request_rides_on_an_existing_grant(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert ask(client, provider_user_id=FARRIER).status_code == 409           # no access: ask for access first
    assert ask(client, provider_user_id=OWNER2).status_code == 404            # not a provider
    assert db.provider_visit_requests.count_documents({}) == 0


@pytest.mark.parametrize("respond_by", ["2020-01-01T00:00:00+00:00", "2030-05-01T09:00:00", "soon", "far"])
def test_the_deadline_is_a_real_future_time_within_thirty_days(client, isolated_app_database, enabled, respond_by):
    seed(isolated_app_database)
    assert ask(client, respond_by=later(days=31) if respond_by == "far" else respond_by).status_code == 422


def test_accepting_plans_one_visit_and_a_retry_returns_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    first = accept(client, rid)
    assert first.status_code == 200, first.text
    vid = first.json()["visit_id"]
    assert first.json()["status"] == "accepted" and vid
    visit = db.provider_visits.find_one({"id": vid})
    assert visit["horse_ids"] == ["vq-h1"] and visit["timing"]["mode"] == "window" and visit["status"] == "planned"
    assert accept(client, rid).json()["visit_id"] == vid and db.provider_visits.count_documents({}) == 1
    assert db.notifications.find_one({"user_id": OWNER1, "event_type": "provider_visit_request.accepted"})


def test_the_provider_may_accept_with_adjusted_timing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    at = later(days=6)
    vid = accept(client, rid, timing={"mode": "exact", "at": at}).json()["visit_id"]
    assert db.provider_visits.find_one({"id": vid})["timing"]["mode"] == "exact"


def test_decline_needs_a_reason_and_closes_the_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    url = f"/api/service-provider/visit-requests/{rid}/decline"
    assert client.post(url, headers=h(VET), json={"reason": "  "}).status_code == 422
    done = client.post(url, headers=h(VET), json={"reason": "Fully booked that week"})
    assert done.json()["status"] == "declined" and done.json()["decision_reason"] == "Fully booked that week"
    assert accept(client, rid).status_code == 409 and db.provider_visits.count_documents({}) == 0
    assert db.notifications.find_one({"user_id": OWNER1, "event_type": "provider_visit_request.declined"})


def test_only_the_requester_withdraws_then_it_cannot_be_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER)).status_code == 409
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(OWNER1)).json()["status"] \
        == "withdrawn"
    assert accept(client, rid).status_code == 409 and db.provider_visits.count_documents({}) == 0


def test_an_unanswered_request_expires_at_its_deadline(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    db.provider_visit_requests.update_one({"id": rid}, {"$set": {"respond_by": "2020-01-01T00:00:00+00:00"}})
    assert client.get("/api/me/provider-visit-requests", headers=h(OWNER1)).json()["items"][0]["status"] == "expired"
    assert accept(client, rid).status_code == 409


def test_accepting_needs_current_access_and_the_visits_switch(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    db.subscriptions.insert_one({"id": "vq-sub-f", "owner_user_id": FARRIER,
                                 "plan_tier_code": "service_provider_premium", "status": "active"})
    assert accept(client, rid, uid=FARRIER).status_code == 404                # someone else's request
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests")
    assert accept(client, rid).status_code == 409
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
    db.horse_provider_assignments.update_many({}, {"$set": {"status": "revoked"}})
    assert accept(client, rid).status_code in (403, 404)
    assert db.provider_visit_requests.find_one({"id": rid})["status"] == "open"
    assert db.provider_visits.count_documents({}) == 0


def test_a_withdrawal_during_accept_cancels_the_new_visit(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    real = pv.plan

    async def plan_then_withdraw(mdb, user, **kw):
        out = await real(mdb, user, **kw)
        await mdb[vr.COLLECTION].update_one({"id": rid}, {"$set": {"status": "withdrawn"}})
        return out
    monkeypatch.setattr(pv, "plan", plan_then_withdraw)
    assert accept(client, rid).status_code == 409
    assert [v["status"] for v in db.provider_visits.find({})] == ["cancelled"]
    assert db.provider_visit_requests.find_one({"id": rid})["visit_id"] is None


def orphan(db, rid):
    """A visit an accept planned but never recorded on the request (the process stopped in between)."""
    db.provider_visits.insert_one({"id": "pvisit_orphan", "operation_id": f"visit-request-{rid}",
                                   "provider_user_id": VET, "barn_id": BARN, "horse_ids": ["vq-h1"],
                                   "category": "vet", "service": "x", "timing": {"mode": "day", "day": "2030-05-01"},
                                   "timing_history": [], "status": "planned", "results": [], "revision": 0,
                                   "created_at": later(), "updated_at": later()})


def test_accepting_needs_the_providers_premium_capability(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    db.subscriptions.delete_many({})
    r = accept(client, rid)
    assert r.status_code == 403 and db.provider_visits.count_documents({}) == 0
    assert db.provider_visit_requests.find_one({"id": rid})["status"] == "open"


def test_an_accept_writes_the_visit_planned_audit_row(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    accept(client, rid)
    assert db.audit_log.count_documents({"action": "provider.visit.planned", "resource_id": vid}) == 1


def test_a_withdrawal_cancels_an_unfinished_accepts_visit_and_tells_the_provider(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    orphan(db, rid)
    client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(OWNER1))
    assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "cancelled"
    told = db.notifications.find_one({"user_id": VET, "event_type": "provider_visit_request.withdrawn"})
    assert (told["title"], told["summary"], told["link"]) == (
        "Visit request no longer open: Spring vaccinations", "There's nothing for you to answer.",
        "/service-provider/visit-requests")


def test_a_retried_accept_on_an_expired_request_cancels_the_unfinished_visit(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    orphan(db, rid)
    db.provider_visit_requests.update_one({"id": rid}, {"$set": {"respond_by": "2020-01-01T00:00:00+00:00"}})
    assert accept(client, rid).status_code == 409
    assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "cancelled"


def test_an_expired_request_cannot_be_withdrawn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    db.provider_visit_requests.update_one({"id": rid}, {"$set": {"respond_by": "2020-01-01T00:00:00+00:00"}})
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(OWNER1)).status_code == 409
    assert db.provider_visit_requests.find_one({"id": rid})["status"] == "open"


def test_a_grant_that_hides_the_owner_keeps_the_requesters_name_from_the_provider(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_provider_assignments.delete_one({"horse_id": "vq-h1"})
    db.horse_access_grants.insert_one({
        "id": "vq-g1", "barn_id": BARN, "horse_id": "vq-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": MANAGER, "granted_by_role": "barn_manager",
        "status": "active", "scope": ["read"], "redactions": ["owner_identity"], "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    row = ask(client).json()
    assert row["requested_by_name"] is None
    seen = client.get("/api/service-provider/visit-requests", headers=h(VET)).json()["items"][0]
    assert seen["requested_by_name"] is None
    note = db.notifications.find_one({"user_id": VET, "event_type": "provider_visit_request.created"})
    assert OWNER1.title() not in note["summary"] and note["summary"].startswith("A client")


def test_a_minor_cannot_send_a_visit_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": OWNER1}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert ask(client).status_code == 403 and db.provider_visit_requests.count_documents({}) == 0


def test_past_timing_and_an_inactive_provider_are_refused(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert ask(client, preferred_timing={"mode": "exact", "at": "2021-05-01T09:00:00+00:00"}).status_code == 422
    db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
    assert ask(client).status_code == 404


def test_a_decline_cancels_a_visit_an_unfinished_accept_left(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = ask(client).json()["id"]
    orphan(db, rid)
    client.post(f"/api/service-provider/visit-requests/{rid}/decline", headers=h(VET), json={"reason": "Booked up"})
    assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "cancelled"


# --- a barn's request (Care's grouped provider visits, FF-10; contract agreed 1 Nov 2026) --------------------------

MANAGER2 = "vq-manager2"
GROUP = {"kind": "care_group_visit", "id": "cgv_test_1"}


@pytest.fixture
def two_managers():
    ROLES[MANAGER2] = ("barn_manager", BARN)   # seed() makes the user and membership for every role
    yield
    ROLES.pop(MANAGER2, None)


def test_a_retried_request_under_one_operation_id_is_one_request(client, isolated_app_database, enabled,
                                                                  two_managers):
    db = seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    first = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="cgv-op-0001",
                source=GROUP)
    assert first.status_code == 201 and first.json()["replayed"] is False and first.json()["source"] == GROUP
    again = ask(client, MANAGER2, horses=("vq-h2", "vq-h1"), preferred_timing=timing, operation_id="cgv-op-0001",
                source=GROUP)                                       # another manager of the barn retries it
    assert again.status_code == 201 and again.json()["replayed"] is True and again.json()["id"] == first.json()["id"]
    assert db.provider_visit_requests.count_documents({}) == 1
    assert db.notifications.count_documents({"event_type": "provider_visit_request.created"}) == 1
    assert db.audit_log.count_documents({"action": "provider_visit_request.created"}) == 1
    other = ask(client, MANAGER, horses=("vq-h1",), preferred_timing=timing, operation_id="cgv-op-0001", source=GROUP)
    assert other.status_code == 409                                  # different content under the same id


def test_an_operation_id_is_the_barns_or_the_owners_and_no_one_else_can_take_it(client, isolated_app_database,
                                                                                 enabled):
    db = seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    mine = ask(client, OWNER1, operation_id="cgv-op-squat", preferred_timing=timing)   # an owner takes the id first
    assert mine.status_code == 201
    barns = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), operation_id="cgv-op-squat", preferred_timing=timing,
                source=GROUP)                                           # the barn's own scope: unaffected
    assert barns.status_code == 201 and barns.json()["id"] != mine.json()["id"] and barns.json()["replayed"] is False
    assert ask(client, OWNER1, operation_id="cgv-op-squat", preferred_timing=timing).json()["replayed"] is True
    assert db.provider_visit_requests.count_documents({}) == 2


def test_a_retry_with_another_note_is_another_request(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    assert ask(client, MANAGER, operation_id="cgv-op-note1", preferred_timing=timing, note="Trot-up").status_code == 201
    assert ask(client, MANAGER, operation_id="cgv-op-note1", preferred_timing=timing, note="Lunge").status_code == 409


@pytest.mark.parametrize("leaves", ["the_barn", "the_role", "the_role_with_a_stale_mirror"])
def test_a_manager_who_has_left_no_longer_acts_on_or_hears_about_the_barns_request(
        client, isolated_app_database, enabled, two_managers, leaves):
    db = seed(isolated_app_database)
    rid = ask(client, MANAGER2, horses=("vq-h1", "vq-h2"), source=GROUP).json()["id"]
    if leaves == "the_barn":       # their membership ends and they belong to another barn
        db.account_memberships.update_one({"user_id": MANAGER2}, {"$set": {"membership_status": "ended",
                                                                          "role_status": "ended"}})
        db.users.update_one({"id": MANAGER2}, {"$set": {"barn_id": OTHER}})
        ROLES[MANAGER2] = ("barn_manager", OTHER)
    elif leaves == "the_role":     # still in the barn, no longer management
        db.users.update_one({"id": MANAGER2}, {"$set": {"role": "groom"}})
        db.account_memberships.update_one({"user_id": MANAGER2}, {"$set": {"role": "groom"}})
        ROLES[MANAGER2] = ("groom", BARN)
    else:                          # demoted on the account; the mirrored membership row still says manager
        db.users.update_one({"id": MANAGER2}, {"$set": {"role": "groom"}})
        db.account_memberships.update_one({"user_id": MANAGER2}, {"$set": {"source": "users_mirror"}})
        ROLES[MANAGER2] = ("groom", BARN)
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2)).status_code == 404
    assert client.get("/api/me/provider-visit-requests", headers=h(MANAGER2)).json()["items"] == []
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER2)).status_code == 409
    accept(client, rid)
    assert not db.notifications.find_one({"user_id": MANAGER2, "event_type": "provider_visit_request.accepted"})
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER)).json()["status"] == "accepted"


def test_a_request_from_before_requested_as_stays_the_requesters(client, isolated_app_database, enabled,
                                                                 two_managers):
    db = seed(isolated_app_database)
    rid = ask(client, MANAGER).json()["id"]
    db.provider_visit_requests.update_one({"id": rid}, {"$unset": {"requested_as": ""}})   # a row from before
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2)).status_code == 404
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER2)).status_code == 409
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER)).status_code == 200
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER)).status_code == 200


def test_a_retry_after_the_horses_ownership_changed_finds_the_same_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": MANAGER}})              # the manager's own horse
    timing = {"mode": "day", "day": later(days=6)[:10]}
    first = ask(client, MANAGER, horses=("vq-h1",), preferred_timing=timing, operation_id="own-op-move1").json()
    assert db.provider_visit_requests.find_one({"id": first["id"]})["requested_as"] == "owner"
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": OWNER1}})               # sold meanwhile
    again = ask(client, MANAGER, horses=("vq-h1",), preferred_timing=timing, operation_id="own-op-move1")
    assert again.status_code == 201 and again.json()["id"] == first["id"] and again.json()["replayed"] is True
    assert db.provider_visit_requests.count_documents({}) == 1
    other = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="own-op-move1")
    assert other.status_code == 409                               # the id is taken for another request


def test_a_manager_asking_only_about_their_own_horse_asks_as_an_owner(client, isolated_app_database, enabled,
                                                                      two_managers):
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "vq-h4", "barn_id": BARN, "name": "Own", "owner_id": MANAGER})
    db.horse_provider_assignments.insert_one({"id": "vq-hpa-vq-h4", "horse_id": "vq-h4", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    rid = ask(client, MANAGER, horses=("vq-h4",)).json()["id"]
    assert db.provider_visit_requests.find_one({"id": rid})["requested_as"] == "owner"
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2)).status_code == 404
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER2)).status_code == 409
    assert ask(client, MANAGER, horses=("vq-h4",), source=GROUP).status_code == 422     # no source on an owner's
    both = ask(client, MANAGER, horses=("vq-h4", "vq-h1")).json()["id"]               # with another's horse: the barn's
    assert db.provider_visit_requests.find_one({"id": both})["requested_as"] == "management"


def test_only_management_names_a_source_and_only_a_known_kind(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert ask(client, OWNER1, source=GROUP).status_code == 422
    assert ask(client, MANAGER, source={"kind": "elsewhere", "id": "x"}).status_code == 422
    assert ask(client, MANAGER, source={"kind": "care_group_visit"}).status_code == 422
    rid = ask(client, MANAGER, source=GROUP).json()["id"]
    listed = client.get("/api/service-provider/visit-requests", headers=h(VET)).json()["items"]
    assert next(r for r in listed if r["id"] == rid)["source"] == GROUP     # the provider sees where it came from
    note = db.notifications.find_one({"event_type": "provider_visit_request.created", "event_id": rid})
    assert "group visit" in note["summary"]


def test_any_current_manager_withdraws_the_barns_request_and_no_one_else(client, isolated_app_database, enabled,
                                                                         two_managers):
    db = seed(isolated_app_database)
    rid = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), source=GROUP).json()["id"]
    for uid in (OWNER1, OUTSIDER):        # an owner on the request, another barn's manager
        assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(uid)).status_code == 409
    out = client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER2))
    assert out.status_code == 200 and out.json()["status"] == "withdrawn"
    assert db.provider_visit_requests.find_one({"id": rid})["withdrawn_by"] == MANAGER2
    assert db.notifications.count_documents({"event_type": "provider_visit_request.withdrawn"}) == 1


def test_an_owners_request_stays_the_owners_even_for_management(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = ask(client, OWNER1).json()["id"]
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER)).status_code == 404
    assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(MANAGER)).status_code == 409
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(OWNER1)).status_code == 200


def test_the_barns_management_follows_its_request_to_the_visit(client, isolated_app_database, enabled,
                                                               two_managers):
    seed(isolated_app_database)
    rid = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), source=GROUP).json()["id"]
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2)).json()["visit_id"] is None
    visit_id = accept(client, rid).json()["visit_id"]
    read = client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2))
    assert read.status_code == 200 and read.json()["visit_id"] == visit_id and read.json()["status"] == "accepted"
    for uid in (OWNER1, OUTSIDER, VET):
        assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(uid)).status_code == 404, uid


def test_a_late_retry_gets_its_request_back_after_the_times_have_passed(client, isolated_app_database, enabled,
                                                                        monkeypatch):
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    first = ask(client, MANAGER, preferred_timing=timing, operation_id="cgv-op-late1", source=GROUP).json()
    real_now = vr._now
    monkeypatch.setattr(vr, "_now", lambda: real_now() + timedelta(days=40))   # timing and deadline both passed
    again = ask(client, MANAGER, preferred_timing=timing, operation_id="cgv-op-late1", source=GROUP)
    assert again.status_code == 201 and again.json()["id"] == first["id"] and again.json()["replayed"] is True
    assert db.provider_visit_requests.count_documents({}) == 1


def test_a_manager_working_in_a_barn_that_is_not_their_home_hears_the_answer(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    away = "vq-away-mgr"   # home barn OTHER as an owner; a management membership in BARN
    db.users.insert_one({"id": away, "barn_id": OTHER, "role": "horse_owner", "full_name": "Away Manager",
                         "email": "vq-away@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_many([
        {"id": "m-away-home", "user_id": away, "account_id": OTHER, "barn_id": OTHER, "account_type": "facility",
         "role": "horse_owner", "role_status": "active", "membership_status": "active"},
        {"id": "m-away-barn", "user_id": away, "account_id": BARN, "barn_id": BARN, "account_type": "facility",
         "role": "barn_manager", "role_status": "active", "membership_status": "active"}])
    ROLES[away] = ("horse_owner", BARN)        # signs in at home, works in BARN through the active-barn header
    try:
        out = ask(client, away, horses=("vq-h1", "vq-h2"), source=GROUP)
        assert out.status_code == 201, out.text
        assert db.provider_visit_requests.find_one({"id": out.json()["id"]})["requested_as"] == "management"
        accept(client, out.json()["id"])
        assert db.notifications.find_one({"user_id": away, "event_type": "provider_visit_request.accepted"})
    finally:
        ROLES.pop(away, None)


def test_a_managers_own_request_under_an_id_never_hides_the_barns_request_under_it(client, isolated_app_database,
                                                                                  enabled, two_managers):
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "vq-h4", "barn_id": BARN, "name": "Own", "owner_id": MANAGER})
    db.horse_provider_assignments.insert_one({"id": "vq-hpa-vq-h4", "horse_id": "vq-h4", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    timing = {"mode": "day", "day": later(days=6)[:10]}
    own = ask(client, MANAGER, horses=("vq-h4",), preferred_timing=timing, operation_id="cgv-op-shad1").json()
    barns = ask(client, MANAGER2, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="cgv-op-shad1",
                source=GROUP).json()
    assert own["id"] != barns["id"]
    again = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="cgv-op-shad1",
                source=GROUP)
    assert again.status_code == 201 and again.json()["id"] == barns["id"] and again.json()["replayed"] is True
    assert db.provider_visit_requests.count_documents({}) == 2


def test_a_legacy_manager_with_no_stored_barn_hears_the_answer_as_their_requests_see_them(
        client, isolated_app_database, enabled):
    from core.tenancy import PRIMARY_BARN_ID
    db = seed(isolated_app_database)
    legacy = "vq-legacy-mgr"   # no barn_id stored: every request puts them in the primary barn
    db.barns.insert_one({"id": PRIMARY_BARN_ID, "name": "Primary", "status": "active"})
    db.users.insert_one({"id": legacy, "role": "barn_manager", "full_name": "Legacy Manager",
                         "email": "vq-legacy@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.horses.insert_many([{"id": "vq-p1", "barn_id": PRIMARY_BARN_ID, "name": "Old", "owner_id": OWNER1},
                           {"id": "vq-p2", "barn_id": PRIMARY_BARN_ID, "name": "Older", "owner_id": OWNER2}])
    db.horse_provider_assignments.insert_many([
        {"id": f"vq-hpa-{x}", "horse_id": x, "barn_id": PRIMARY_BARN_ID, "provider_user_id": VET,
         "status": "active", "category": "vet"} for x in ("vq-p1", "vq-p2")])
    ROLES[legacy] = ("barn_manager", PRIMARY_BARN_ID)
    try:
        out = ask(client, legacy, horses=("vq-p1", "vq-p2"), source=GROUP)
        assert out.status_code == 201, out.text
        assert db.provider_visit_requests.find_one({"id": out.json()["id"]})["requested_as"] == "management"
        accept(client, out.json()["id"])
        assert db.notifications.find_one({"user_id": legacy, "event_type": "provider_visit_request.accepted"})
    finally:
        ROLES.pop(legacy, None)


# --- the owner side asks (founder 31 Oct 2026; lead 1 Nov: owner-record people are owners) -------------------------

def test_an_owner_through_an_owner_record_asks_as_an_owner(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "vq-rec-1", "barn_id": BARN, "user_id": OWNER1})
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": "vq-rec-1"}})
    out = ask(client, OWNER1)
    assert out.status_code == 201, out.text
    assert db.provider_visit_requests.find_one({"id": out.json()["id"]})["requested_as"] == "owner"


def test_a_guardian_asks_only_with_the_switch_and_the_scope_and_a_leasee_never(client, isolated_app_database, enabled,
                                                                              monkeypatch):
    # Lead, 1 Nov 2026 (R1): asking a provider to visit a minor's horse is a care decision. Founder C20 (8 Nov): a
    # guardian may ask, through a standing link granting RELATIONSHIP_ADMINISTRATION, once guardian_visit_requests
    # is switched on.
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    kid, guard, lessee = "vq-kid", "vq-guard", "vq-lessee"
    for uid, role, extra in ((kid, "horse_owner", {"minor_status": "minor_13_to_17", "student_profile_id": "s_vq"}),
                             (guard, "parent", {}), (lessee, "horse_owner", {})):
        ROLES[uid] = (role, BARN)
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_vq", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": kid})
    db.guardian_links.insert_one({"id": "gl_vq", "barn_id": BARN, "guardian_user_id": guard,
                                  "student_profile_id": "s_vq", "status": "active",
                                  "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"], "version": 1})
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid, "lessee_user_ids": [lessee]}})
    db.horse_access_grants.insert_one({"id": "vq-lease", "barn_id": BARN, "horse_id": "vq-h1", "grant_type": "lessee",
                                       "grantee_user_id": lessee, "status": "active", "scope": ["read", "request"],
                                       "ends_at": later(days=30)})
    try:
        assert vr.guardian_scope() is None
        assert ask(client, guard).status_code == 404                 # the switch is off: the guardian cannot ask
        assert ask(client, kid).status_code == 403                   # the minor never sends one
        assert ask(client, lessee).status_code == 404                # a leasee reads, and does not ask
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
        out = ask(client, guard)
        assert out.status_code == 201, out.text
        row = db.provider_visit_requests.find_one({"id": out.json()["id"]})
        assert row["requested_as"] == "owner" and row["requested_by"] == guard
        db.guardian_links.update_one({"id": "gl_vq"}, {"$set": {"disputed": True}})
        assert ask(client, guard, service="Farrier check").status_code == 404   # a link that does not stand
        db.guardian_links.update_one({"id": "gl_vq"}, {"$set": {"disputed": False, "authority_scopes": ["COMMUNICATION"]}})
        assert ask(client, guard, service="Farrier check").status_code == 404   # messaging isn't a care decision
        db.guardian_links.update_one({"id": "gl_vq"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        assert ask(client, guard, service="Farrier check").status_code == 201   # the scope back, so the guardian asks
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
        assert ask(client, guard, service="Switched off").status_code == 404    # the switch off again
        ON, OFF = "visit_requests,provider_visits,guardian_visit_requests", "visit_requests,provider_visits"
        first = db.provider_visit_requests.find_one({"requested_by": guard, "service": "Farrier check"})
        assert first["requested_as"] == "owner" and first["requested_through"] == "guardian"   # kept: made as guardian
        db.horses.update_one({"id": "vq-h2"}, {"$set": {"owner_id": guard}})

        import asyncio
        import os
        from motor.motor_asyncio import AsyncIOMotorClient

        async def classify():
            motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                mdb = motor[db.name]
                minors = await mdb.horses.find_one({"id": "vq-h1"}, {"_id": 0})
                return await vr.is_owner_request(mdb, {"id": guard, "role": "parent", "barn_id": BARN}, [minors], BARN)
            finally:
                motor.close()
        # Switch off: the guardian speaks for their own horse only, and the ward's isn't an owner's request of theirs.
        own = ask(client, guard, horses=("vq-h2",), service="Own horse")
        assert own.status_code == 201 and db.provider_visit_requests.find_one({"id": own.json()["id"]})["requested_through"] is None
        assert ask(client, guard, horses=("vq-h2", "vq-h1"), service="Both").status_code == 404
        assert asyncio.run(classify()) is False
        # Switch on: they speak for the ward's horse as for their own, in one request with both.
        monkeypatch.setenv("PROVIDER_FEATURES", ON)
        both = ask(client, guard, horses=("vq-h2", "vq-h1"), service="Both")
        assert both.status_code == 201, both.text
        assert db.provider_visit_requests.find_one({"id": both.json()["id"]})["requested_through"] == "guardian"
        assert asyncio.run(classify()) is True
        # A guardian who is also the barn's management: off, they ask for the ward's horse as the barn, as any manager
        # does; on, the horse is one they speak for, so it's their own request, as for a manager who owns the horse.
        monkeypatch.setenv("PROVIDER_FEATURES", OFF)
        db.users.update_one({"id": guard}, {"$set": {"role": "barn_manager"}})
        db.account_memberships.update_one({"user_id": guard}, {"$set": {"role": "barn_manager"}})
        ROLES[guard] = ("barn_manager", BARN)
        out = ask(client, guard, service="As the barn")
        assert out.status_code == 201, out.text
        assert db.provider_visit_requests.find_one({"id": out.json()["id"]})["requested_as"] == "management"
        monkeypatch.setenv("PROVIDER_FEATURES", ON)
        out = ask(client, guard, service="As the guardian")
        assert out.status_code == 201, out.text
        row = db.provider_visit_requests.find_one({"id": out.json()["id"]})
        assert row["requested_as"] == "owner" and row["requested_through"] == "guardian"
    finally:
        for uid in (kid, guard, lessee):
            ROLES.pop(uid, None)


def test_a_guardian_asks_only_for_a_ward_known_to_be_a_minor(client, isolated_app_database, enabled, monkeypatch):
    # As a guardian grants access (leasee_grants.owner_standing, known_only): a ward whose age isn't known answers for
    # their own horse, and the guardian doesn't ask in their place.
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        db.student_profiles.update_one({"id": "s_vq2"}, {"$set": {"minor_status": "unknown"}})
        db.users.update_one({"id": kid}, {"$unset": {"minor_status": ""}})
        assert ask(client, guard).status_code == 404
        db.student_profiles.update_one({"id": "s_vq2"}, {"$set": {"minor_status": "minor_13_to_17"}})
        db.users.update_one({"id": kid}, {"$set": {"minor_status": "minor_13_to_17"}})
        assert ask(client, guard).status_code == 201
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


@pytest.mark.parametrize("lapse", ["suspended", "disputed", "switched_off"])
def test_a_guardians_request_is_theirs_only_while_their_link_still_stands(client, isolated_app_database, enabled,
                                                                        monkeypatch, lapse):
    # Fails closed (lead, 2 Nov 2026): once the link stops standing, or the switch goes off, the guardian no longer
    # reads, lists, withdraws or hears about it, and the provider finds it no longer open to accept.
    ON = "visit_requests,provider_visits,guardian_visit_requests"
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        monkeypatch.setenv("PROVIDER_FEATURES", ON)
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        answered = ask(client, guard, service="Answered while standing").json()["id"]
        assert accept(client, answered).status_code == 200
        told = {"user_id": guard, "event_type": {"$regex": "^provider_visit_request"}}
        assert db.notifications.count_documents(told) == 1                       # standing, the guardian is told
        # An accept that planned its visit and stopped before recording it (the state _cancel_unfinished heals).
        crashed = ask(client, guard, service="Accept that stopped").json()["id"]
        assert accept(client, crashed).status_code == 200
        db.provider_visit_requests.update_one({"id": crashed}, {"$set": {"status": "open", "visit_id": None}})
        told_before = db.notifications.count_documents(told)
        rid = ask(client, guard).json()["id"]
        listed_only = ask(client, guard, service="Only listed").json()["id"]
        assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(guard)).status_code == 200
        if lapse == "switched_off":
            monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
        else:
            db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"status": "suspended"} if lapse == "suspended"
                                                             else {"disputed": True}})
        assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(guard)).status_code == 404
        assert client.get("/api/me/provider-visit-requests", headers=h(guard)).json()["items"] == []
        assert client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(guard)).status_code == 409
        assert accept(client, rid).status_code == 409                            # answering finds it closed
        listed = {r["id"]: r["status"] for r in client.get("/api/service-provider/visit-requests", headers=h(VET)).json()["items"]}
        assert listed[rid] == "withdrawn" and listed[answered] == "accepted"    # and the list says so
        assert listed[listed_only] == "withdrawn"                                # reading the list closes it too
        assert listed[crashed] == "withdrawn"
        stored = db.provider_visit_requests.find({"id": {"$in": [rid, listed_only, crashed]}})
        assert {(r["status"], r["closed_reason"]) for r in stored} == {("closed", "asker_no_longer_speaks")}
        assert db.provider_visits.find_one({"operation_id": f"visit-request-{crashed}"})["status"] == "cancelled"
        closes = list(db.audit_log.find({"action": "provider_visit_request.closed"}, {"_id": 0}))
        assert {e["resource_id"] for e in closes} == {rid, listed_only, crashed}  # each close audited, once
        assert {e["barn_id"] for e in closes} == {BARN} and {e["actor_role"] for e in closes} == {"system"}
        assert [e["resource_id"] for e in closes if e["metadata"]["visit_cancelled"]] == [crashed]
        client.get("/api/service-provider/visit-requests", headers=h(VET))
        assert db.audit_log.count_documents({"action": "provider_visit_request.closed"}) == 3
        assert db.notifications.count_documents(told) == told_before             # nothing more to the guardian
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


def test_a_closed_request_reads_to_the_provider_exactly_as_a_withdrawn_one(client, isolated_app_database, monkeypatch):
    """The same fields, and the same values apart from ids and dates; the same refusal when it is answered."""
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        owners = ask(client, OWNER1).json()["id"]
        assert client.post(f"/api/me/provider-visit-requests/{owners}/withdraw", headers=h(OWNER1)).status_code == 200
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        closed, withdrawn = [ask(client, guard).json()["id"] for _ in range(2)]
        assert client.post(f"/api/me/provider-visit-requests/{withdrawn}/withdraw", headers=h(guard)).status_code == 200
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"status": "suspended"}})
        listed = client.get("/api/service-provider/visit-requests", headers=h(VET)).json()["items"]
        rows = {r["id"]: r for r in listed}
        assert db.provider_visit_requests.find_one({"id": closed})["status"] == "closed"
        dates = ("created_at", "decided_at", "respond_by", "preferred_timing")

        def same(row):
            return {k: bool(v) if k in dates else v for k, v in row.items() if k != "id"}
        assert same(rows[closed]) == same(rows[withdrawn]) and rows[closed]["status"] == "withdrawn"
        assert set(rows[closed]) == set(rows[withdrawn]) == set(rows[owners])
        for answer, body in (("accept", None), ("decline", {"reason": "Away that week"})):
            refused = [client.post(f"/api/service-provider/visit-requests/{rid}/{answer}", headers=h(VET), json=body)
                       for rid in (closed, withdrawn, owners)]
            assert [(r.status_code, r.json()["detail"]) for r in refused] \
                == [(409, "This request is no longer open.")] * 3, answer
        # One notice each, word for word the same, however often the provider looks or answers.
        told = {rid: list(db.notifications.find({"user_id": VET, "event_id": rid,
                                                 "event_type": {"$ne": "provider_visit_request.created"}}))
                for rid in (closed, withdrawn, owners)}
        own = ("_id", "id", "event_id", "occurred_at", "created_at")
        notices = [[{k: v for k, v in n.items() if k not in own} for n in told[rid]]
                   for rid in (closed, withdrawn, owners)]
        assert len(notices[0]) == 1 and notices[0] == notices[1] == notices[2]
        assert notices[0][0]["title"] == "Visit request no longer open: Spring vaccinations"
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


@pytest.mark.parametrize("how", ["withdrawn", "closed"])
def test_a_failed_notice_never_undoes_the_end_of_a_request(client, isolated_app_database, monkeypatch, how):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        rid = ask(client, guard).json()["id"]
        orphan(db, rid)

        async def fails(*_a, **_k):
            raise RuntimeError("synthetic notice failure")
        monkeypatch.setattr(vr, "_notify", fails)
        if how == "withdrawn":
            done = client.post(f"/api/me/provider-visit-requests/{rid}/withdraw", headers=h(guard))
            assert done.status_code == 200 and done.json()["status"] == "withdrawn"
        else:
            db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"status": "suspended"}})
            listed = client.get("/api/service-provider/visit-requests", headers=h(VET))
            assert listed.status_code == 200 and listed.json()["items"][0]["status"] == "withdrawn"
            assert db.audit_log.count_documents({"action": "provider_visit_request.closed", "resource_id": rid}) == 1
        assert db.provider_visit_requests.find_one({"id": rid})["status"] == how
        assert db.provider_visits.find_one({"id": "pvisit_orphan"})["status"] == "cancelled"   # the rest still runs
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


def test_a_manager_who_owns_through_an_owner_record_asks_as_an_owner(client, isolated_app_database, enabled,
                                                                     two_managers):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "vq-rec-m", "barn_id": BARN, "user_id": MANAGER})
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": "vq-rec-m"}})
    rid = ask(client, MANAGER).json()["id"]
    assert db.provider_visit_requests.find_one({"id": rid})["requested_as"] == "owner"
    assert client.get(f"/api/provider-visit-requests/{rid}", headers=h(MANAGER2)).status_code == 404
    assert ask(client, MANAGER, source=GROUP).status_code == 422


def test_is_owner_request_answers_for_each_kind_of_horse_set(client, isolated_app_database, enabled):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "vq-rec-m", "barn_id": BARN, "user_id": MANAGER})
    db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": "vq-rec-m"}})

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        mdb = motor[db.name]
        try:
            h1 = await mdb.horses.find_one({"id": "vq-h1"}, {"_id": 0})
            h2 = await mdb.horses.find_one({"id": "vq-h2"}, {"_id": 0})
            far = await mdb.horses.find_one({"id": "vq-h3"}, {"_id": 0})
            manager = {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}
            return (await vr.is_owner_request(mdb, manager, [h1], BARN),
                    await vr.is_owner_request(mdb, manager, [h1, h2], BARN),
                    await vr.is_owner_request(mdb, manager, [h1], OTHER),
                    await vr.is_owner_request(mdb, manager, [], BARN),
                    await vr.is_owner_request(mdb, manager, [far], None))
        finally:
            motor.close()
    assert asyncio.run(go()) == (True, False, False, False, False)


def _minor_and_guardian(db, kid="vq-kid2", guard="vq-guard2"):
    for uid, role, extra in ((kid, "horse_owner", {"minor_status": "minor_13_to_17", "student_profile_id": "s_vq2"}),
                             (guard, "parent", {})):
        ROLES[uid] = (role, BARN)
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_vq2", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": kid})
    db.guardian_links.insert_one({"id": "gl_vq2", "barn_id": BARN, "guardian_user_id": guard,
                                  "student_profile_id": "s_vq2", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})
    return kid, guard


def test_a_record_person_who_also_guards_a_minor_co_owner_asks_in_their_own_right(client, isolated_app_database,
                                                                                 enabled, monkeypatch):
    # Care's #906: owner_side_basis checks owner records before guardianship, so own authority wins and the
    # refusal of guardian-initiated requests (lead R1; C20's switch off) does not catch them.
    from core import provider_visit_requests as vr
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        db.owners.insert_one({"id": "vq-rec-g", "barn_id": BARN, "user_id": guard})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid, "secondary_owner_ids": ["vq-rec-g"]}})
        assert vr.guardian_scope() is None
        out = ask(client, guard)
        assert out.status_code == 201, out.text
        row = db.provider_visit_requests.find_one({"id": out.json()["id"]})
        assert row["requested_as"] == "owner" and row["requested_by"] == guard
        # With the switch on too, their own authority comes first: not a guardian's request.
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        out = ask(client, guard, service="Switched on")
        assert out.status_code == 201, out.text
        assert db.provider_visit_requests.find_one({"id": out.json()["id"]})["requested_through"] is None
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


def test_a_payer_on_a_minors_record_who_also_guards_the_minor_still_cannot_ask(client, isolated_app_database,
                                                                              enabled, monkeypatch):
    # An account link on a minor's own owner record is never the owner side (founder B7-5); as the minor's guardian
    # they come back as guardian, which cannot ask while C20's switch is off (lead R1).
    db = seed(isolated_app_database)
    kid, guard = _minor_and_guardian(db)
    try:
        db.owners.insert_one({"id": "vq-rec-kid", "barn_id": BARN, "user_id": kid, "account_user_id": guard})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": "vq-rec-kid"}})
        assert ask(client, guard).status_code == 404
        assert db.provider_visit_requests.count_documents({}) == 0
        # The refusal is the guardian rule, not "nobody": with the switch on and the scope, the same person may ask.
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        assert ask(client, guard).status_code == 201
    finally:
        for uid in (kid, guard):
            ROLES.pop(uid, None)


def by_operation(db, user, barn_id, operation_id):
    """core.provider_visit_requests.get_by_operation on the test database (Care calls it in-process)."""
    import asyncio
    import os

    from motor.motor_asyncio import AsyncIOMotorClient

    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await vr.get_by_operation(motor[db.name], user, barn_id, operation_id)
        finally:
            motor.close()
    return asyncio.run(run())


def test_management_settles_a_send_whose_request_id_was_lost_by_its_operation_id(client, isolated_app_database,
                                                                                 enabled, two_managers):
    db = seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    made = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="cgv-lost-0001",
               source=GROUP).json()
    db.horses.update_one({"id": "vq-h2"}, {"$set": {"barn_id": OTHER}})   # a horse moved before the send was settled
    retry = ask(client, MANAGER, horses=("vq-h1", "vq-h2"), preferred_timing=timing, operation_id="cgv-lost-0001",
                source=GROUP)
    assert retry.status_code == 404                     # create checks the horses before it finds the operation
    found = by_operation(db, {"id": MANAGER2, "role": "barn_manager", "barn_id": BARN}, BARN, "cgv-lost-0001")
    assert found["id"] == made["id"] and found["status"] == "open" and found["source"] == GROUP
    assert set(found) == set(made) - {"replayed"}       # the same view get() gives, nothing more
    assert by_operation(db, {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}, BARN, "cgv-never-sent") is None
    assert db.provider_visit_requests.count_documents({}) == 1


def test_only_the_barns_current_management_looks_up_its_operation(client, isolated_app_database, enabled):
    from fastapi import HTTPException

    db = seed(isolated_app_database)
    timing = {"mode": "day", "day": later(days=6)[:10]}
    assert ask(client, OWNER1, operation_id="cgv-owners-01", preferred_timing=timing).status_code == 201
    manager = {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}
    assert by_operation(db, manager, BARN, "cgv-owners-01") is None     # an owner's request is not the barn's
    made = ask(client, MANAGER, operation_id="cgv-barns-01", preferred_timing=timing, source=GROUP)
    assert made.status_code == 201
    assert by_operation(db, manager, BARN, "cgv-barns-01")["id"] == made.json()["id"]     # the barn's own: found
    for who in ({"id": OWNER1, "role": "horse_owner", "barn_id": BARN},        # an owner
                {"id": OUTSIDER, "role": "barn_manager", "barn_id": OTHER},     # another barn's manager
                {"id": MANAGER, "role": "rider", "barn_id": BARN}):              # left the role
        try:
            by_operation(db, who, BARN, "cgv-barns-01")
        except HTTPException as exc:
            assert exc.status_code == 404
        else:
            raise AssertionError(f"{who['id']} read the barn's request")
    outsider = {"id": OUTSIDER, "role": "barn_manager", "barn_id": OTHER}
    assert by_operation(db, outsider, OTHER, "cgv-barns-01") is None              # their own barn has none
    for bad in ("short", None, "has space in it", "x" * 121):
        try:
            by_operation(db, manager, BARN, bad)
        except HTTPException as exc:
            assert exc.status_code == 422
        else:
            raise AssertionError(f"{bad!r} was accepted")
def test_a_visit_a_request_planned_names_its_request_for_the_owner_and_the_barn(client, isolated_app_database,
                                                                                 enabled):
    seed(isolated_app_database)
    rid = ask(client).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    for uid in (OWNER1, MANAGER):          # the owner side and the barn's management read the horse's visits
        items = client.get("/api/horses/vq-h1/provider-visits", headers=h(uid)).json()["items"]
        assert next(i for i in items if i["id"] == vid)["request_id"] == rid, uid


def test_a_visit_the_provider_planned_under_a_requests_operation_id_names_no_request(client, isolated_app_database,
                                                                                     enabled):
    seed(isolated_app_database)
    other = ask(client, OWNER2, horses=("vq-h2",)).json()["id"]        # an open request, never accepted
    timing = {"mode": "exact", "at": later(days=4)}
    forged = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["vq-h2"], "category": "vet", "service": "Check", "timing": timing,
        "operation_id": f"visit-request-{other}"})                   # the provider chooses a direct visit's id
    plain = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["vq-h2"], "category": "vet", "service": "Check", "timing": timing})
    assert forged.status_code == 201 and plain.status_code == 201, (forged.text, plain.text)
    items = client.get("/api/horses/vq-h2/provider-visits", headers=h(OWNER2)).json()["items"]
    assert {i["id"]: i["request_id"] for i in items} == {forged.json()["id"]: None, plain.json()["id"]: None}


def test_a_visit_planned_first_under_a_requests_id_on_another_horse_names_no_request(client, isolated_app_database,
                                                                                     enabled):
    seed(isolated_app_database)
    rid = ask(client).json()["id"]                                        # asks about vq-h1 only
    squat = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["vq-h2"], "category": "vet", "service": "Check", "timing": {"mode": "exact", "at": later(days=4)},
        "operation_id": f"visit-request-{rid}"})                         # planned first, on another horse
    assert squat.status_code == 201, squat.text
    took = accept(client, rid)                                            # the accept returns the visit already made
    assert took.status_code == 200 and took.json()["visit_id"] == squat.json()["id"]
    items = client.get("/api/horses/vq-h2/provider-visits", headers=h(OWNER2)).json()["items"]
    assert next(i for i in items if i["id"] == squat.json()["id"])["request_id"] is None

