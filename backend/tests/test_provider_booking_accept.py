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
    # FF-27-R001: a listing needs the Provider plan, so a provider off the plan holds a request only when the plan
    # lapses after it arrives.
    db.users.update_one({"id": VET}, {"$set": {"subscription_status": "canceled"}})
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


# ---- review round 1: the gaps an independent review found -----------------------------------------------------

def test_planning_at_a_passed_time_asks_for_a_new_one(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    past = {"mode": "day", "day": "2020-01-02"}
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": past}})
    stale = plan(client, rid)
    assert stale.status_code == 409 and "new time" in stale.json()["detail"] and visits(db) == []
    assert client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(VET),
                       json={"timing": past}).status_code == 422
    day = (datetime.now(timezone.utc) + timedelta(days=4)).date().isoformat()
    fresh = client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(VET),
                        json={"timing": {"mode": "day", "day": day}})
    assert fresh.status_code == 200, fresh.text
    assert visits(db)[0]["timing"] == {"mode": "day", "day": day} and fresh.json()["accepted_timing"]["day"] == day


def test_an_accept_whose_planning_failed_still_tells_everyone_and_a_retry_plans(client, isolated_app_database, enabled,
                                                                              monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    from core import provider_visits as pv
    real = pv.plan

    async def broken(*args, **kwargs):
        raise pv.HTTPException(503, "Visits are unavailable for a moment.")
    monkeypatch.setattr(pv, "plan", broken)
    assert accept(client, rid).status_code == 503
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "accepted"
    assert db.notifications.count_documents({"event_type": "provider_booking_request.accepted"}) == 1
    assert db.audit_log.count_documents({"action": "provider_booking_request.accepted", "resource_id": rid}) == 1
    monkeypatch.setattr(pv, "plan", real)
    healed = accept(client, rid)
    assert healed.status_code == 200 and healed.json()["status"] == "planned" and len(visits(db)) == 1
    assert db.notifications.count_documents({"event_type": "provider_booking_request.accepted"}) == 1   # not repeated
    for action in ("provider_booking_request.accepted", "provider_booking_request.planned"):   # each once
        assert db.audit_log.count_documents({"action": action, "resource_id": rid}) == 1, action
    assert db.audit_log.count_documents({"action": "provider.visit.planned"}) == 1


def test_a_withdrawn_or_lapsed_accepted_request_takes_a_stray_visit_with_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    for case in ("withdraw", "lapse"):
        horse = "bk-h1" if case == "withdraw" else "bk-h2"
        rid = send(client, lid, horse_ids=[horse]).json()["id"]
        accept(client, rid)
        share(client, rid)
        # A plan that wrote its visit and stopped before the request said "planned".
        db.provider_visits.insert_one({"id": f"pvisit-stray-{case}", "provider_user_id": VET, "status": "planned",
                                       "operation_id": f"booking-{rid}", "horse_ids": [horse], "results": [],
                                       "revision": 0, "barn_id": "bk-barn"})
        if case == "withdraw":
            assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 200
        else:
            db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
            provider_list(client)
            db.users.update_one({"id": OWNER}, {"$set": {"account_status": "active"}})
        assert db.provider_visits.find_one({"id": f"pvisit-stray-{case}"})["status"] == "cancelled", case


def test_planning_is_the_requests_own_provider_s_and_needs_the_capability(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    premium(db, VET3)
    assert plan(client, rid, VET3).status_code == 404
    db.subscriptions.delete_many({"owner_user_id": VET})
    # FF-27-R001: the seed puts the provider on the Provider plan on their user row too, so the plan lapses there.
    db.users.update_one({"id": VET}, {"$set": {"subscription_status": "canceled"}})
    assert plan(client, rid).status_code == 403
    assert visits(db) == []


def test_a_fully_shared_accepted_request_does_not_lapse_at_its_share_deadline(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"share_by": later(minutes=-1)}})
    assert provider_list(client).json()["items"][0]["status"] == "accepted"
    assert plan(client, rid).status_code == 200


def test_a_share_whose_grant_was_revoked_no_longer_counts(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    db.horse_access_grants.update_many({"grantee_user_id": VET}, {"$set": {"status": "revoked"}})
    assert plan(client, rid).status_code == 409
    db.provider_booking_requests.update_one({"id": rid}, {"$set": {"share_by": later(minutes=-1)}})
    provider_list(client)
    assert db.provider_booking_requests.find_one({"id": rid})["lapsed_reason"] == "not_shared_in_time"


def test_the_provider_hears_when_the_last_horse_is_shared(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1", "bk-h4"]).json()["id"]
    accept(client, rid)
    share(client, rid, OWNER)
    assert db.notifications.count_documents({"user_id": VET, "event_type": "provider_booking_request.ready_to_plan"}) == 0
    share(client, rid, OWNER2)
    told = db.notifications.find_one({"user_id": VET, "event_type": "provider_booking_request.ready_to_plan"})
    assert told and "bk-h" not in str(told.get("summary"))                       # names, never ids
    assert db.audit_log.count_documents({"action": "provider_booking_request.planned", "resource_id": rid}) == 0


# ---- CodeRabbit round 1 --------------------------------------------------------------------------------------------

def _stray(db, rid, horse="bk-h1", day=None):
    day = day or (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    db.provider_visits.insert_one({"id": f"pvisit-stray-{rid}", "provider_user_id": VET, "status": "planned",
                                   "operation_id": f"booking-{rid}", "horse_ids": [horse], "results": [],
                                   "revision": 0, "barn_id": "bk-barn", "timing": {"mode": "day", "day": day},
                                   "timing_history": []})
    return f"pvisit-stray-{rid}"


def test_any_withdrawal_takes_a_stray_visit_with_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]                                          # still waiting, never accepted here
    vid = _stray(db, rid)
    assert client.post(f"/api/me/booking-requests/{rid}/withdraw", headers=h(OWNER)).status_code == 200
    assert db.provider_visits.find_one({"id": vid})["status"] == "cancelled"


def test_a_share_whose_grant_was_revoked_is_asked_for_and_given_again(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    db.horse_access_grants.update_many({"grantee_user_id": VET}, {"$set": {"status": "revoked"}})
    assert accept(client, rid).json()["status"] == "accepted"                    # not reachable: not planned
    assert db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.share_asked_on_accept"})
    assert share(client, rid).status_code == 200
    assert db.horse_access_grants.count_documents({"grantee_user_id": VET, "status": "active"}) == 1
    assert plan(client, rid).status_code == 200 and len(visits(db)) == 1


def test_a_replayed_plan_moves_an_interrupted_visit_to_the_new_time(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    vid = _stray(db, rid)                                                         # written before "planned" stuck
    day = (datetime.now(timezone.utc) + timedelta(days=6)).date().isoformat()
    r = client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(VET),
                    json={"timing": {"mode": "day", "day": day}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "planned" and r.json()["visit_id"] == vid and len(visits(db)) == 1
    assert db.provider_visits.find_one({"id": vid})["timing"] == {"mode": "day", "day": day}


def test_a_planned_replay_sends_a_planned_notice_that_never_went(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    accept(client, rid)
    db.notifications.delete_many({"event_type": "provider_booking_request.planned"})   # it failed to go
    accept(client, rid)
    plan(client, rid)
    assert db.notifications.count_documents({"event_type": "provider_booking_request.planned"}) == 1


def test_a_retried_accept_does_not_plan_while_provider_visits_is_off(client, isolated_app_database, enabled,
                                                                    monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid).json()["id"]
    accept(client, rid)
    share(client, rid)
    monkeypatch.setenv("PROVIDER_FEATURES", SWITCHES)                              # provider_visits off
    assert accept(client, rid).status_code == 409 and visits(db) == []


# ---- CodeRabbit round 2: overlapping plans, a cancelled visit, the audit trail -----------------------------------

def _day(n):
    return (datetime.now(timezone.utc) + timedelta(days=n)).date().isoformat()


def _plan_at(client, rid, day, uid=VET):
    return client.post(f"/api/service-provider/booking-requests/{rid}/plan", headers=h(uid),
                       json={"timing": {"mode": "day", "day": day}})


def _accepted_and_shared(client, db, horse="bk-h1"):
    lid = ready(client)
    rid = send(client, lid, horse_ids=[horse]).json()["id"]
    assert accept(client, rid).json()["status"] == "accepted"
    assert share(client, rid).status_code == 200
    return rid


@pytest.mark.parametrize("order", ["a stale time written meanwhile", "the other plan finished first"])
def test_a_planned_request_keeps_its_visits_time_when_two_plans_overlap(client, isolated_app_database, enabled,
                                                                       monkeypatch, order):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_visits as pv
    real = pv.plan
    other = {"mode": "day", "day": _day(5)}

    async def overlapped(mdb, user, **kwargs):
        monkeypatch.setattr(pv, "plan", real)
        if order == "a stale time written meanwhile":     # the other caller wrote its time and stopped
            await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": other}})
        else:                                              # the other caller planned at its time and finished
            visit, _ = await real(mdb, user, **{**kwargs, "timing": other})
            await mdb.provider_booking_requests.update_one(
                {"id": rid}, {"$set": {"status": "planned", "visit_id": visit["id"], "accepted_timing": other}})
        return await real(mdb, user, **kwargs)
    monkeypatch.setattr(pv, "plan", overlapped)
    r = _plan_at(client, rid, _day(8))
    assert r.status_code == 200, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    linked = db.provider_visits.find_one({"id": row["visit_id"]})
    assert row["status"] == "planned" and len(visits(db)) == 1
    assert row["accepted_timing"] == linked["timing"], (row["accepted_timing"], linked["timing"])
    assert r.json()["accepted_timing"] == linked["timing"]


def test_a_retry_never_links_a_visit_the_provider_cancelled(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    day = _day(2)
    vid = _stray(db, rid, day=day)                                                  # an interrupted plan wrote it
    from core import provider_visits as pv
    real = pv.plan

    async def cancelled_meanwhile(mdb, user, **kwargs):                             # the provider cancels it now
        await mdb.provider_visits.update_one({"id": vid}, {"$set": {"status": "cancelled"}})
        return await real(mdb, user, **kwargs)
    monkeypatch.setattr(pv, "plan", cancelled_meanwhile)
    r = _plan_at(client, rid, day)                                                  # the same time: no reschedule
    assert r.status_code == 409, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "visit_cancelled" and not row.get("visit_id")
    assert len(visits(db)) == 1                                                     # no second visit either


def test_an_accepted_request_whose_visit_was_cancelled_reads_as_closed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    day = _day(2)
    vid = _stray(db, rid, day=day)
    db.provider_visits.update_one({"id": vid}, {"$set": {"status": "cancelled"}})   # cancelled before "planned" stuck
    seen = next(i for i in mine(client).json()["items"] if i["id"] == rid)
    assert seen["status"] == "lapsed" and seen["lapsed_reason"] == "visit_cancelled"
    assert _plan_at(client, rid, day).status_code == 409 and accept(client, rid).status_code == 409
    assert len(visits(db)) == 1 and not db.provider_booking_requests.find_one({"id": rid}).get("visit_id")



def test_another_providers_visit_under_the_same_operation_closes_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    # Operation ids are unique per provider only: another provider may plan (and cancel) a visit of their own that
    # happens to carry this request's operation id.
    db.provider_visits.insert_one({"id": "pvisit-other", "provider_user_id": VET3, "status": "cancelled",
                                   "operation_id": f"booking-{rid}", "horse_ids": ["bk-h9"], "results": [],
                                   "revision": 1, "barn_id": "other-barn", "timing": {"mode": "day", "day": _day(2)},
                                   "timing_history": []})
    assert next(i for i in mine(client).json()["items"] if i["id"] == rid)["status"] == "accepted"
    r = plan(client, rid)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "planned" and r.json()["visit_id"] != "pvisit-other"

def _lose_progress_audits(db, rid):
    row = db.provider_booking_requests.find_one({"id": rid})
    db.audit_log.delete_many({"resource_id": {"$in": [rid, row.get("visit_id")]}})
    return row


def _progress_counts(db, rid, vid):
    return [db.audit_log.count_documents({"action": "provider_booking_request.accepted", "resource_id": rid}),
            db.audit_log.count_documents({"action": "provider_booking_request.planned", "resource_id": rid}),
            db.audit_log.count_documents({"action": "provider.visit.planned", "resource_id": vid})]


def test_another_providers_failed_accept_writes_nothing_on_the_booking(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    premium(db, VET3)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    assert accept(client, rid).json()["status"] == "planned"
    row = _lose_progress_audits(db, rid)                                           # its audit rows were lost
    assert accept(client, rid, VET3).status_code == 404
    assert db.audit_log.count_documents({"resource_id": {"$in": [rid, row["visit_id"]]}}) == 0
    accept(client, rid)                                                            # its own provider's retry heals
    assert _progress_counts(db, rid, row["visit_id"]) == [1, 1, 1]


def test_concurrent_retries_record_each_step_once(client, isolated_app_database, enabled):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    assert accept(client, rid).json()["status"] == "planned"
    row = _lose_progress_audits(db, rid)
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(lambda _: accept(client, rid).status_code, range(4)))
    assert codes == [200] * 4
    assert _progress_counts(db, rid, row["visit_id"]) == [1, 1, 1]


def test_an_audit_row_that_failed_to_write_is_written_by_the_next_retry(client, isolated_app_database, enabled,
                                                                        monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    from core import audit
    real = audit.build_entry
    failed = []

    def flaky(**kwargs):   # the write stops before its row is stored
        if kwargs.get("action") == "provider_booking_request.accepted" and not failed:
            failed.append(1)
            raise RuntimeError("the audit store went away")
        return real(**kwargs)
    monkeypatch.setattr(audit, "build_entry", flaky)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    first = accept(client, rid)
    assert first.status_code == 200 and first.json()["status"] == "planned"       # the accept stands (fail-open)
    vid = first.json()["visit_id"]
    assert failed and _progress_counts(db, rid, vid) == [0, 1, 1]
    accept(client, rid)
    accept(client, rid)
    assert _progress_counts(db, rid, vid) == [1, 1, 1]



@pytest.mark.parametrize("meanwhile", ["a newer copy lands", "a stale copy lands"])
def test_overlapping_time_copies_leave_the_visits_time(client, isolated_app_database, enabled, monkeypatch, meanwhile):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real_plan, real_timing = pv.plan, bk._visit_timing
    other, newer, stale = ({"mode": "day", "day": _day(n)} for n in (5, 11, 3))

    async def other_plan_first(mdb, user, **kwargs):   # another plan finished first: this one loses the race
        monkeypatch.setattr(pv, "plan", real_plan)
        visit, _ = await real_plan(mdb, user, **{**kwargs, "timing": other})
        await mdb.provider_booking_requests.update_one(
            {"id": rid}, {"$set": {"status": "planned", "visit_id": visit["id"], "accepted_timing": other}})
        return await real_plan(mdb, user, **kwargs)

    async def raced(mdb, row):   # this copy read the visit; before it writes, another copy lands
        monkeypatch.setattr(bk, "_visit_timing", real_timing)
        seen = await real_timing(mdb, row)
        if meanwhile == "a newer copy lands":    # a third plan moved the visit and copied its new time
            await mdb.provider_visits.update_one({"id": row["visit_id"]}, {"$set": {"timing": newer}})
            await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": newer}})
        else:                                    # a slower copy wrote the time it read earlier
            await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": stale}})
        return seen
    monkeypatch.setattr(pv, "plan", other_plan_first)
    monkeypatch.setattr(bk, "_visit_timing", raced)
    r = _plan_at(client, rid, _day(8))
    assert r.status_code == 200, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    linked = db.provider_visits.find_one({"id": row["visit_id"]})
    assert row["status"] == "planned" and len(visits(db)) == 1
    assert row["accepted_timing"] == linked["timing"], (row["accepted_timing"], linked["timing"])


# ---- the request follows its visit (lead, 22 Nov 2026: as visit requests do) -----------------------------------

def _cancel_visit(client, vid, db, uid=VET):
    rev = db.provider_visits.find_one({"id": vid})["revision"]
    return client.post(f"/api/service-provider/visits/{vid}/cancel", headers=h(uid),
                       json={"reason": "Called away.", "expected_revision": rev})


def _move_visit(client, vid, db, day, uid=VET):
    rev = db.provider_visits.find_one({"id": vid})["revision"]
    return client.post(f"/api/service-provider/visits/{vid}/reschedule", headers=h(uid),
                       json={"timing": {"mode": "day", "day": day}, "reason": "Clashes.", "expected_revision": rev})


def _told(db, event, uid=OWNER):
    return db.notifications.count_documents({"user_id": uid, "event_type": f"provider_booking_request.{event}"})


def _interrupted_plan(client, db, monkeypatch, rid):
    """A plan that wrote its visit and stopped before the request read as planned."""
    from core import provider_visits as pv
    real = pv.plan

    async def stops(*args, **kwargs):
        monkeypatch.setattr(pv, "plan", real)
        await real(*args, **kwargs)
        raise pv.HTTPException(503, "Stopped.")
    monkeypatch.setattr(pv, "plan", stops)
    assert plan(client, rid).status_code == 503
    visit = db.provider_visits.find_one({"operation_id": f"booking-{rid}"})
    assert visit and db.provider_booking_requests.find_one({"id": rid})["status"] == "accepted"
    return visit["id"]


def test_a_planned_requests_cancelled_visit_shows_and_the_requester_is_told(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    assert _cancel_visit(client, vid, db).status_code == 200
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "planned" and row["visit_status"] == "cancelled" and row["visit_id"] == vid
    seen = next(i for i in mine(client).json()["items"] if i["id"] == rid)
    assert seen["status"] == "planned" and seen["visit_status"] == "cancelled"
    assert next(i for i in provider_list(client).json()["items"] if i["id"] == rid)["visit_status"] == "cancelled"
    assert _told(db, "visit_cancelled") == 1
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.visit_cancelled"})
    assert told["link"] == f"/me/booking-requests/{rid}"
    assert accept(client, rid).status_code == 200 and _told(db, "visit_cancelled") == 1   # a replay repeats nothing


def test_a_moved_visit_moves_its_planned_request_and_the_requester_is_told_each_time(client, isolated_app_database,
                                                                                    enabled):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    for n, day in enumerate((_day(10), _day(12)), start=1):
        assert _move_visit(client, vid, db, day).status_code == 200
        row = db.provider_booking_requests.find_one({"id": rid})
        assert row["accepted_timing"] == db.provider_visits.find_one({"id": vid})["timing"] == {"mode": "day",
                                                                                                "day": day}
        assert _told(db, "visit_moved") == n
    assert next(i for i in mine(client).json()["items"] if i["id"] == rid)["accepted_timing"]["day"] == _day(12)


@pytest.mark.parametrize("bookings", ["on", "off"])
def test_cancelling_an_interrupted_plans_visit_closes_the_accepted_request_at_once(client, isolated_app_database,
                                                                                  enabled, monkeypatch, bookings):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _interrupted_plan(client, db, monkeypatch, rid)
    if bookings == "off":                                                         # bookings off: the visit is its own
        monkeypatch.setenv("PROVIDER_FEATURES", "directory,provider_visits")
    assert _cancel_visit(client, vid, db).status_code == 200
    row = db.provider_booking_requests.find_one({"id": rid})                       # no read in between
    if bookings == "off":
        assert row["status"] == "accepted" and _told(db, "visit_cancelled") == 0
        return
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "visit_cancelled" and not row.get("visit_id")
    assert _told(db, "visit_cancelled") == 1


def test_a_cancel_landing_while_the_plan_finishes_closes_the_request(client, isolated_app_database, enabled,
                                                                      monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _stray(db, rid, day=_day(2))                                            # passes the planned check below
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real = pv.reschedule

    async def cancelled_after_the_check(mdb, user, visit_id, **kwargs):
        moved = await real(mdb, user, visit_id, **kwargs)
        # The provider cancels now, through the visits route's own steps, before the request reads as planned.
        cancelled = await pv.cancel(mdb, user, visit_id, reason="Called away.", expected_revision=moved["revision"])
        await bk.visit_changed(mdb, cancelled, "cancelled")
        return moved                                                              # what the plan saw: planned
    monkeypatch.setattr(pv, "reschedule", cancelled_after_the_check)
    assert _plan_at(client, rid, _day(6)).status_code == 409
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "visit_cancelled" and not row.get("visit_id")
    assert db.provider_visits.find_one({"id": vid})["status"] == "cancelled" and _told(db, "visit_cancelled") == 1


def test_another_providers_visit_under_the_same_operation_changes_nothing_when_cancelled(client,
                                                                                         isolated_app_database,
                                                                                         enabled):
    db = seed(isolated_app_database)
    premium(db)
    premium(db, VET3)
    rid = _accepted_and_shared(client, db)
    db.provider_visits.insert_one({"id": "pvisit-vet3", "provider_user_id": VET3, "status": "planned",
                                   "operation_id": f"booking-{rid}", "horse_ids": ["bk-h9"], "results": [],
                                   "revision": 0, "barn_id": "other-barn", "timing": {"mode": "day", "day": _day(2)},
                                   "timing_history": []})
    assert _cancel_visit(client, "pvisit-vet3", db, VET3).status_code == 200
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "accepted"
    assert _told(db, "visit_cancelled") == 0
    assert plan(client, rid).json()["status"] == "planned"


def test_a_plan_that_finishes_after_another_moved_its_visit_reads_the_visits_time(client, isolated_app_database,
                                                                                 enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_visits as pv
    real = pv.plan
    moved_to = {"mode": "day", "day": _day(11)}

    async def moved_meanwhile(mdb, user, **kwargs):
        monkeypatch.setattr(pv, "plan", real)
        visit, created = await real(mdb, user, **kwargs)                          # this plan writes the visit
        await pv.reschedule(mdb, user, visit["id"], timing=moved_to, reason="Another plan.",
                            expected_revision=visit["revision"])                  # another plan moves it, and stops
        return visit, created                                                     # this plan holds its snapshot
    monkeypatch.setattr(pv, "plan", moved_meanwhile)
    r = _plan_at(client, rid, _day(8))
    assert r.status_code == 200, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    linked = db.provider_visits.find_one({"id": row["visit_id"]})
    assert linked["timing"] == moved_to and row["accepted_timing"] == linked["timing"], row["accepted_timing"]


@pytest.mark.parametrize("replay", ["accept", "plan"])
def test_a_planned_replay_takes_the_time_an_interrupted_plan_moved_its_visit_to(client, isolated_app_database,
                                                                               enabled, replay):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    moved = {"mode": "day", "day": _day(13)}
    # A plan that moved the visit inside _plan (not through the visit routes) and stopped before reconciling.
    db.provider_visits.update_one({"id": vid}, {"$set": {"timing": moved}, "$inc": {"revision": 1}})
    r = accept(client, rid) if replay == "accept" else plan(client, rid)
    assert r.status_code == 200, r.text
    assert r.json()["accepted_timing"] == moved
    assert db.provider_booking_requests.find_one({"id": rid})["accepted_timing"] == moved


def test_a_read_that_closed_the_request_before_the_cancel_hook_still_leaves_the_requester_told(
        client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _interrupted_plan(client, db, monkeypatch, rid)
    from core import provider_booking_requests as bk
    real = bk.visit_changed

    async def read_first(mdb, visit, event):   # a read settles the request between the cancel and the hook's lookup
        stored = await mdb.provider_booking_requests.find_one({"id": rid}, {"_id": 0})
        assert (await bk._settle(mdb, stored))["status"] == "lapsed"
        return await real(mdb, visit, event)
    monkeypatch.setattr(bk, "visit_changed", read_first)
    assert _cancel_visit(client, vid, db).status_code == 200
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "lapsed" and row["lapsed_reason"] == "visit_cancelled"
    assert _told(db, "visit_cancelled") == 1


def test_a_planned_replay_never_reports_a_time_the_request_no_longer_holds(client, isolated_app_database, enabled,
                                                                           monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    held = db.provider_visits.find_one({"id": vid})["timing"]
    stale = {"mode": "day", "day": _day(3)}
    from core import provider_booking_requests as bk
    real_timing = bk._visit_timing

    async def stale_write_meanwhile(mdb, row):   # after the replay read the request, a slower copy writes an old time
        monkeypatch.setattr(bk, "_visit_timing", real_timing)
        await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": stale}})
        return await real_timing(mdb, row)
    monkeypatch.setattr(bk, "_visit_timing", stale_write_meanwhile)
    r = plan(client, rid)
    assert r.status_code == 200, r.text
    stored = db.provider_booking_requests.find_one({"id": rid})["accepted_timing"]
    assert stored == held and r.json()["accepted_timing"] == held, (stored, r.json()["accepted_timing"])


def test_a_copy_that_stops_after_a_newer_time_landed_leaves_the_newer_time(client, isolated_app_database, enabled,
                                                                          monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real_plan, real_stored = pv.plan, bk._stored
    other, newer = {"mode": "day", "day": _day(5)}, {"mode": "day", "day": _day(11)}

    async def other_plan_first(mdb, user, **kwargs):   # another plan finished first: this one loses the race
        monkeypatch.setattr(pv, "plan", real_plan)
        visit, _ = await real_plan(mdb, user, **{**kwargs, "timing": other})
        await mdb.provider_booking_requests.update_one(
            {"id": rid}, {"$set": {"status": "planned", "visit_id": visit["id"], "accepted_timing": other}})
        return await real_plan(mdb, user, **kwargs)

    async def newer_lands_after_the_read(mdb, row_id):   # this copy read the request; a newer copy lands next
        monkeypatch.setattr(bk, "_stored", real_stored)
        seen = await real_stored(mdb, row_id)
        await mdb.provider_visits.update_one({"id": seen["visit_id"]}, {"$set": {"timing": newer}})
        await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": newer}})

        async def stops(*_):   # then this copy stops, before it checks again
            raise RuntimeError("the worker stopped")
        monkeypatch.setattr(bk, "_visit_timing", stops)
        return seen
    monkeypatch.setattr(pv, "plan", other_plan_first)
    monkeypatch.setattr(bk, "_stored", newer_lands_after_the_read)
    with pytest.raises(RuntimeError):
        _plan_at(client, rid, _day(8))
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["accepted_timing"] == db.provider_visits.find_one({"id": row["visit_id"]})["timing"] == newer


# ---- a cancel whose hook never ran: reads and retries make it up (CodeRabbit round 4) --------------------------

def _hook_never_runs(monkeypatch):
    """The visit route saved the cancel and stopped (or the hook failed) before visit_changed ran."""
    from core import provider_booking_requests as bk

    async def stopped(*_args, **_kwargs):
        return 0
    monkeypatch.setattr(bk, "visit_changed", stopped)


def test_a_planned_requests_cancel_whose_hook_never_ran_shows_on_the_next_read(client, isolated_app_database,
                                                                                enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    _hook_never_runs(monkeypatch)
    assert _cancel_visit(client, vid, db).status_code == 200
    assert db.provider_booking_requests.find_one({"id": rid})["visit_status"] == "planned"
    assert _told(db, "visit_cancelled") == 0
    seen = next(i for i in mine(client).json()["items"] if i["id"] == rid)
    assert seen["status"] == "planned" and seen["visit_status"] == "cancelled"
    assert _told(db, "visit_cancelled") == 1
    provider_list(client)
    assert _told(db, "visit_cancelled") == 1                                       # once per cancel


def test_an_accepted_requests_cancel_whose_hook_never_ran_is_told_by_the_read_that_closes_it(client,
                                                                                            isolated_app_database,
                                                                                            enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _interrupted_plan(client, db, monkeypatch, rid)
    _hook_never_runs(monkeypatch)
    assert _cancel_visit(client, vid, db).status_code == 200
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "accepted"
    seen = next(i for i in mine(client).json()["items"] if i["id"] == rid)
    assert seen["status"] == "lapsed" and seen["lapsed_reason"] == "visit_cancelled"
    assert _told(db, "visit_cancelled") == 1
    db.notifications.delete_many({"event_type": "provider_booking_request.visit_cancelled"})   # a read that stopped
    mine(client)
    assert _told(db, "visit_cancelled") == 1                                       # the next read tells, once


def test_a_plan_finishing_after_a_cancel_whose_hook_never_ran_shows_the_cancel(client, isolated_app_database, enabled,
                                                                              monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _stray(db, rid, day=_day(2))
    from core import provider_visits as pv
    real = pv.reschedule

    async def cancelled_after_the_check(mdb, user, visit_id, **kwargs):
        moved = await real(mdb, user, visit_id, **kwargs)
        await pv.cancel(mdb, user, visit_id, reason="Called away.", expected_revision=moved["revision"])
        return moved                                                              # and the route's hook never ran
    monkeypatch.setattr(pv, "reschedule", cancelled_after_the_check)
    r = _plan_at(client, rid, _day(6))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "planned" and r.json()["visit_status"] == "cancelled"
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["visit_id"] == vid and row["visit_status"] == "cancelled"
    assert _told(db, "visit_cancelled") == 1 and _told(db, "planned") == 0


def test_a_finishing_plan_checks_the_stored_request_when_two_other_plans_moved_the_visit(client, isolated_app_database,
                                                                                        enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk
    real_timing = bk._visit_timing
    at_b = {"mode": "day", "day": _day(12)}

    async def b_then_c(mdb, row):   # after this plan finalized: B moves the visit and copies B; C moves it back, stops
        monkeypatch.setattr(bk, "_visit_timing", real_timing)
        visit = await mdb.provider_visits.find_one({"id": row["visit_id"]}, {"_id": 0})
        await mdb.provider_visits.update_one({"id": visit["id"]}, {"$set": {"timing": at_b}})
        await mdb.provider_booking_requests.update_one({"id": rid}, {"$set": {"accepted_timing": at_b}})
        await mdb.provider_visits.update_one({"id": visit["id"]}, {"$set": {"timing": visit["timing"]}})
        return await real_timing(mdb, row)
    monkeypatch.setattr(bk, "_visit_timing", b_then_c)
    r = _plan_at(client, rid, _day(8))
    assert r.status_code == 200, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["accepted_timing"] == db.provider_visits.find_one({"id": row["visit_id"]})["timing"] == {"mode": "day",
                                                                                                    "day": _day(8)}


def test_a_cancel_hook_that_read_the_request_before_the_plan_finished_still_shows_the_cancel(client,
                                                                                            isolated_app_database,
                                                                                            enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]                                  # planned
    from core import provider_booking_requests as bk

    async def read_before_the_plan_finished(mdb, visit, event):   # the hook's read: still accepted, one version back
        stored = await mdb.provider_booking_requests.find_one({"id": rid}, {"_id": 0})
        await bk._settle(mdb, {**stored, "status": "accepted", "version": stored["version"] - 1})
        return 1
    monkeypatch.setattr(bk, "visit_changed", read_before_the_plan_finished)
    assert _cancel_visit(client, vid, db).status_code == 200
    row = db.provider_booking_requests.find_one({"id": rid})
    assert row["status"] == "planned" and row["visit_status"] == "cancelled" and _told(db, "visit_cancelled") == 1


def test_a_cancel_landing_just_before_the_planned_notice_sends_only_the_cancel(client, isolated_app_database, enabled,
                                                                              monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real_tell = bk._tell_planned

    async def cancelled_first(mdb, row):   # the plan followed its visit; the provider cancels before the notice
        monkeypatch.setattr(bk, "_tell_planned", real_tell)
        visit = await mdb.provider_visits.find_one({"id": row["visit_id"]}, {"_id": 0})
        cancelled = await pv.cancel(mdb, {"id": visit["provider_user_id"]}, visit["id"], reason="Called away.",
                                    expected_revision=visit["revision"])
        await bk.visit_changed(mdb, cancelled, "cancelled")                       # the cancel's own notice goes
        return await real_tell(mdb, row)                                          # with the row read before it
    monkeypatch.setattr(bk, "_tell_planned", cancelled_first)
    assert plan(client, rid).status_code == 200
    assert db.provider_booking_requests.find_one({"id": rid})["visit_status"] == "cancelled"
    assert _told(db, "visit_cancelled") == 1 and _told(db, "planned") == 0


def test_a_cancel_landing_after_the_planned_notice_read_the_visit_still_reads_after_it(client, isolated_app_database,
                                                                                      enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real_status = bk._visit_status

    async def cancelled_after_the_read(mdb, row):   # the notice read the visit planned; then the cancel and its notice
        monkeypatch.setattr(bk, "_visit_status", real_status)
        status = await real_status(mdb, row)
        visit = await mdb.provider_visits.find_one({"id": row["visit_id"]}, {"_id": 0})
        cancelled = await pv.cancel(mdb, {"id": visit["provider_user_id"]}, visit["id"], reason="Called away.",
                                    expected_revision=visit["revision"])
        await bk.visit_changed(mdb, cancelled, "cancelled")
        return status                                                             # the planned notice resumes
    monkeypatch.setattr(bk, "_visit_status", cancelled_after_the_read)
    assert plan(client, rid).status_code == 200
    cancel = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.visit_cancelled"})
    planned = db.notifications.find_one({"user_id": OWNER, "event_type": "provider_booking_request.planned"})
    assert cancel and planned
    assert planned["created_at"] < cancel["created_at"], (planned["created_at"], cancel["created_at"])
    newest_first = [n["event_type"] for n in db.notifications.find(
        {"user_id": OWNER, "event_type": {"$in": [cancel["event_type"], planned["event_type"]]}}).sort("created_at", -1)]
    assert newest_first == [cancel["event_type"], planned["event_type"]]       # the bell's order: the cancel reads last


def test_the_planned_write_itself_records_the_visits_time(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    from core import provider_booking_requests as bk

    async def stops(*_args, **_kwargs):   # the plan stops right after its planned write, before following the visit
        raise RuntimeError("the worker stopped")
    monkeypatch.setattr(bk, "_follow_visit", stops)
    with pytest.raises(RuntimeError):
        _plan_at(client, rid, _day(8))
    row = db.provider_booking_requests.find_one({"id": rid})                       # the stored row, no read since
    assert row["status"] == "planned"
    assert row["accepted_timing"] == db.provider_visits.find_one({"id": row["visit_id"]})["timing"] == {
        "mode": "day", "day": _day(8)}


# ---- independent review at bff83fb3 --------------------------------------------------------------------------------

@pytest.mark.parametrize("retry", ["accept", "plan"])
def test_a_retry_without_a_new_time_keeps_the_time_the_provider_moved_the_visit_to(client, isolated_app_database,
                                                                                   enabled, monkeypatch, retry):
    db = seed(isolated_app_database)
    premium(db)
    rid = _accepted_and_shared(client, db)
    vid = _interrupted_plan(client, db, monkeypatch, rid)
    assert _move_visit(client, vid, db, _day(10)).status_code == 200              # the provider moves it themselves
    r = accept(client, rid) if retry == "accept" else plan(client, rid)            # a retry that gives no time
    assert r.status_code == 200, r.text
    row = db.provider_booking_requests.find_one({"id": rid})
    moved = {"mode": "day", "day": _day(10)}
    assert row["status"] == "planned" and db.provider_visits.find_one({"id": vid})["timing"] == moved
    assert row["accepted_timing"] == moved


def test_overlapping_reads_tell_a_cancel_once(client, isolated_app_database, enabled, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    _hook_never_runs(monkeypatch)
    assert _cancel_visit(client, vid, db).status_code == 200
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: mine(client).status_code, range(4))) == [200] * 4
    assert _told(db, "visit_cancelled") == 1


def test_a_double_submitted_accept_returns_one_result(client, isolated_app_database, enabled):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda _: accept(client, rid), range(4)))
    assert [a.status_code for a in answers] == [200] * 4, [a.text for a in answers if a.status_code != 200]
    assert len({a.json()["visit_id"] for a in answers}) == 1 and len(visits(db)) == 1


def test_a_move_whose_hook_never_ran_is_told_on_the_next_read(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    vid = accept(client, rid).json()["visit_id"]
    _hook_never_runs(monkeypatch)
    assert _move_visit(client, vid, db, _day(10)).status_code == 200
    seen = next(i for i in mine(client).json()["items"] if i["id"] == rid)
    assert seen["accepted_timing"] == {"mode": "day", "day": _day(10)} and _told(db, "visit_moved") == 1
    mine(client)
    assert _told(db, "visit_moved") == 1


def test_an_accept_whose_request_closed_while_planning_says_nothing_untrue_and_is_audited(client,
                                                                                         isolated_app_database,
                                                                                         enabled, monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    rid = send(client, lid, share_records=True).json()["id"]
    from core import provider_booking_requests as bk
    from core import provider_visits as pv
    real = pv.plan

    async def withdrawn_meanwhile(mdb, user, **kwargs):   # the requester withdraws while the accept plans the visit
        monkeypatch.setattr(pv, "plan", real)
        out = await real(mdb, user, **kwargs)
        owner = await mdb.users.find_one({"id": OWNER}, {"_id": 0})
        await bk.withdraw(mdb, owner, rid)
        return out
    monkeypatch.setattr(pv, "plan", withdrawn_meanwhile)
    assert accept(client, rid).status_code == 409
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "withdrawn"
    assert db.notifications.count_documents({"event_type": "provider_booking_request.accepted"}) == 0
    assert db.audit_log.count_documents({"action": "provider_booking_request.accepted", "resource_id": rid}) == 1
