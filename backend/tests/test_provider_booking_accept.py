"""FF-27-R009 booking requests, second part (B2): the provider accepts, the owner side shares, and the visit is planned
through Providers' own visit workflow (core/provider_booking_requests.py). Behind PROVIDER_FEATURES=directory_bookings
with directory; planning also needs provider_visits and the provider's Premium planning capability.

Founder B-Q2, 22 Nov 2026 10:54:48Z: "Ofter the owner the option to share records at the time when request is sent,
so there is no dead time in providing care. If owner does not select to share care records with request, sent
notification to share records when provider accepts." B-Q4, 10:55:04Z: "B-Q4 14 days"."""
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_provider_booking_requests import (MANAGER, OWNER, OWNER2, SWITCHES, VET, VET3, decline, h, later, mine,  # noqa: F401
                                                  provider_list, ready, seed, send, step_ups)

ON = SWITCHES + ",provider_visits"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def premium(db, uid=VET):
    db.subscriptions.insert_one({"id": f"sub-{uid}", "owner_user_id": uid, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})


def accept(client, rid, uid=VET, **body):
    return client.post(f"/api/service-provider/booking-requests/{rid}/accept", headers=h(uid), json=body or None)


def plan(client, rid, uid=VET):
    return client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(uid))


def share(client, rid, uid=OWNER):
    return client.post(f"/api/booking-requests/{rid}/share", headers=h(uid))


def visits(db):
    return list(db.provider_visits.find({}, {"_id": 0}))


# ---- the switches and the capability ---------------------------------------------------------------------------

def test_accepting_and_planning_are_404_while_bookings_are_off(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,provider_visits")
    assert accept(client, "pbk_x").status_code == 404
    assert plan(client, "pbk_x").status_code == 404


def test_planning_needs_provider_visits_and_the_premium_capability(client, isolated_app_database, enabled,
                                                                   monkeypatch):
    db = seed(isolated_app_database)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    assert accept(client, rid).status_code == 403                                   # not Premium: no planning
    premium(db)
    monkeypatch.setenv("PROVIDER_FEATURES", SWITCHES)                                # provider_visits off
    assert accept(client, rid).status_code == 409
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "requested" and visits(db) == []


# ---- shared at send: accepting plans the visit -----------------------------------------------------------------

def test_accepting_a_shared_request_confirms_availability_and_plans_the_visit_once(client, isolated_app_database,
                                                                                  enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, horse_ids=["bk-h1", "bk-h2"], share_records=True).json()["id"]
    r = accept(client, rid)
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["status"] == "planned" and row["availability"] == "confirmed" and row["visit_id"]
    planned = visits(db)
    assert len(planned) == 1 and sorted(planned[0]["horse_ids"]) == ["bk-h1", "bk-h2"]
    assert planned[0]["operation_id"] == f"booking-{rid}" and planned[0]["service"] == "Spring vaccinations"
    assert planned[0]["timing"]["mode"] == "window"
    again = accept(client, rid)                                                     # a retry plans nothing new
    assert again.status_code == 200 and again.json()["visit_id"] == row["visit_id"] and len(visits(db)) == 1
    seen = mine(client).json()["items"][0]
    assert seen["status"] == "planned" and seen["availability"] == "confirmed" and seen["visit_id"] == row["visit_id"]
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.planned"})
    assert told and told["link"] == f"/me/booking-requests/{rid}"
    assert db.audit_log.find_one({"action": "provider_booking_request.accepted", "resource_id": rid})


def test_the_provider_may_confirm_a_different_time(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    day = (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat()
    r = accept(client, rid, timing={"mode": "day", "day": day})
    assert r.status_code == 200, r.text
    assert r.json()["accepted_timing"] == {"mode": "day", "day": day}
    assert visits(db)[0]["timing"]["mode"] == "day"
    comet = send(client, lid, horse_ids=["bk-h2"], share_records=True).json()["id"]   # Bella now has a grant
    assert accept(client, comet, timing={"mode": "day", "day": "2020-01-02"}).status_code == 422   # not in the past


# ---- not shared yet: accepted, the owner side asked, 14 days ----------------------------------------------------

def test_accepting_an_unshared_request_asks_the_owner_side_to_share_within_fourteen_days(client, isolated_app_database,
                                                                                       enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, horse_ids=["bk-h1"]).json()["id"]
    r = accept(client, rid)
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["status"] == "accepted" and row["availability"] == "confirmed" and visits(db) == []
    share_by = datetime.fromisoformat(row["share_by"])
    assert timedelta(days=13, hours=23) < share_by - datetime.now(timezone.utc) <= timedelta(days=14)
    asked = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.share_asked_on_accept"})
    assert asked and asked["subject_horse_ids"] == ["bk-h1"] and asked["link"] == f"/booking-requests/{rid}"
    assert plan(client, rid).status_code == 409                                     # nothing to plan with yet
    assert share(client, rid).status_code == 200                                    # the owner side shares
    planned = plan(client, rid)
    assert planned.status_code == 200, planned.text
    assert planned.json()["status"] == "planned" and len(visits(db)) == 1
    assert plan(client, rid).json()["visit_id"] == planned.json()["visit_id"] and len(visits(db)) == 1


def test_a_managers_request_plans_once_every_owner_side_has_shared(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1", "bk-h4"]).json()["id"]
    assert accept(client, rid).json()["status"] == "accepted"
    asked = {n["user_id"] for n in db.notifications.find({"event_type": "provider_booking_request.share_asked_on_accept"})}
    assert asked == {OWNER, OWNER2}
    share(client, rid, OWNER)
    assert plan(client, rid).status_code == 409                                     # Dancer is not shared yet
    share(client, rid, OWNER2)
    assert plan(client, rid).status_code == 200 and sorted(visits(db)[0]["horse_ids"]) == ["bk-h1", "bk-h4"]


def test_an_accepted_request_lapses_when_nothing_is_shared_in_fourteen_days(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"share_by": later(minutes=-1)}})
    item = provider_list(client).json()["items"][0]
    assert item["status"] == "lapsed"
    assert db.provider_booking_requests.find_one({"id": rid})["lapsed_reason"] == "not_shared_in_time"
    assert share(client, rid).status_code == 409 and plan(client, rid).status_code == 409


def test_an_accepted_request_is_not_expired_by_its_old_respond_by(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"respond_by": later(minutes=-1)}})
    assert mine(client).json()["items"][0]["status"] == "accepted"                 # answered in time
    assert share(client, rid).status_code == 200 and plan(client, rid).status_code == 200


# ---- what accepting re-checks (FF-27-AC013) ---------------------------------------------------------------------

def test_accepting_re_checks_the_listing_the_terms_and_the_standing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    sid = client.post("/api/service-provider/service-menu", headers=h(VET), json={
        "name": "Spring shots", "description": "Core vaccines", "location_type": "barn_visit", "price_type": "fixed",
        "price": 90, "terms": "24h cancellation."}).json()["id"]
    by_menu = send(client, lid, service_id=sid, custom_title=None, details=None).json()["id"]
    client.put(f"/api/service-provider/service-menu/{sid}", headers=h(VET), json={"terms": "48h cancellation."})
    changed = accept(client, by_menu)
    assert changed.status_code == 409 and "terms" in changed.json()["detail"]      # terms changed since it was sent
    plain = send(client, lid).json()["id"]
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "restricted"}})
    assert accept(client, plain).status_code == 409                                 # the listing is not shown now
    db.provider_listings.update_one({"id": lid}, {"$set": {"state": "listed"}})
    db.horses.update_one({"id": "bk-h1"}, {"$set": {"owner_id": OWNER2}})          # sold since it was sent
    assert accept(client, plain).status_code == 409
    assert db.provider_booking_requests.find_one({"id": plain})["status"] == "lapsed" and visits(db) == []


def test_only_the_requests_own_provider_accepts_and_only_while_it_waits(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    premium(db, VET3)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    assert accept(client, rid, VET3).status_code == 404
    other = send(client, lid, horse_ids=["bk-h2"]).json()["id"]                     # Bella now has a grant
    assert decline(client, other).status_code == 200
    assert accept(client, other).status_code == 409
    gone = send(client, lid, horse_ids=["bk-h2"]).json()["id"]
    db.provider_booking_requests.update_one({"id": gone}, {"$set": {"respond_by": later(minutes=-1)}})
    assert accept(client, gone).status_code == 409                                  # expired unanswered


def test_a_provider_cannot_decline_once_they_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    assert decline(client, rid).status_code == 409


def test_the_requester_withdraws_an_accepted_request_before_the_visit_is_planned(client, isolated_app_database,
                                                                               enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    w = client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER))
    assert w.status_code == 200 and w.json()["status"] == "withdrawn"
    assert share(client, rid).status_code == 409 and plan(client, rid).status_code == 409
    done = send(client, lid, share_records=True).json()["id"]
    accept(client, done)
    assert client.post(f"/api/me/booking-requests/{done}/withdraw", headers=h(OWNER)).status_code == 409   # planned


def test_an_accepted_request_lapses_when_the_requester_loses_standing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1"]).json()["id"]
    accept(client, rid)
    share(client, rid, OWNER)
    db.users.update_one({"id": MANAGER}, {"$set": {"role": "groom"}})
    assert plan(client, rid).status_code == 409
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "requester_no_longer_stands" and visits(db) == []
