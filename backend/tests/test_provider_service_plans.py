"""FF-46-R006 recurring provider service plans (core/provider_service_plans.py on
core/agreement_lifecycle.py), behind PROVIDER_FEATURES=service_plans. Founder
A25 with QR-103/104/106. Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "sp-barn"
FARRIER, OTHER_FARRIER, OWNER, CO_OWNER, KID, STRANGER = ("sp-farrier", "sp-farrier-2", "sp-owner", "sp-co",
                                                          "sp-kid", "sp-stranger")
ROLES = {FARRIER: "farrier", OTHER_FARRIER: "farrier", OWNER: "horse_owner", CO_OWNER: "horse_owner",
         KID: "horse_owner", STRANGER: "horse_owner"}
BASE = "/api/service-plans"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_plans")


@pytest.fixture
def no_plan_indexes(isolated_app_database):
    """The plans collection with no indexes, before and after the test.

    isolated_app_database empties each collection but keeps its indexes, so the indexes an earlier test (or an
    earlier copy of ensure_indexes) made stay in place. Dropping the collection lets the test see the indexes this
    code makes, and leaves none of them behind for the next test.
    """
    isolated_app_database.provider_service_plans.drop()
    yield isolated_app_database
    isolated_app_database.provider_service_plans.drop()


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def day(n):
    # The server's day is UTC's: a local date runs a day behind it in the US evening (2 Nov 2026).
    return (datetime.now(timezone.utc).date() + timedelta(days=n)).isoformat()


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17"} if uid == KID else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([
        {"id": "sp-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER, "secondary_owner_ids": [CO_OWNER]},
        {"id": "sp-h2", "barn_id": BARN, "name": "Kid's pony", "owner_id": KID}])
    db.horse_provider_assignments.insert_many([
        {"id": f"sp-a-{h}", "horse_id": h, "barn_id": BARN, "provider_user_id": FARRIER, "status": "active",
         "category": "farrier"} for h in ("sp-h1", "sp-h2")])
    return db


TERMS = {"service": "Trim and balance", "category": "farrier", "price_cents": 9000, "cadence": "every_6_weeks"}


def offer(client, horse="sp-h1", uid=FARRIER, **over):
    body = {"horse_id": horse, "terms": TERMS, "effective_from": day(7), "ends_on": day(187), **over}
    return client.post("/api/service-provider/service-plans", headers=h(uid), json=body)


def accept_v(client, plan, number=1, uid=OWNER):
    version = next(v for v in plan["versions"] if v["number"] == number)
    return client.post(f"{BASE}/{plan['id']}/versions/{number}/decision", headers=h(uid),
                       json={"accept": True, "terms_hash": version["terms_hash"]})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert offer(client).status_code == 404
    assert client.get("/api/me/service-plans", headers=h(OWNER)).status_code == 404
    assert client.get(f"{BASE}/x", headers=h(OWNER)).status_code == 404


def test_a_provider_offers_and_an_owner_accepts_the_exact_terms(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    made = offer(client)
    assert made.status_code == 201, made.text
    plan = made.json()
    assert plan["status"]["state"] == "not_started" and plan["versions"][0]["proposed_side"] == "provider"
    assert db.notifications.count_documents({"user_id": {"$in": [OWNER, CO_OWNER]},
                                             "event_type": "provider_service_plan.offered"}) == 2
    listed = client.get("/api/me/service-plans", headers=h(CO_OWNER)).json()["items"]
    assert [p["id"] for p in listed] == [plan["id"]]
    stale = client.post(f"{BASE}/{plan['id']}/versions/1/decision", headers=h(OWNER),
                        json={"accept": True, "terms_hash": "0" * 64})
    assert stale.status_code == 409
    done = accept_v(client, plan)
    assert done.status_code == 200 and done.json()["versions"][0]["status"] == "accepted"
    assert done.json()["versions"][0]["decided_side"] == "owner" and "decided_by" not in done.json()["versions"][0]
    seen = client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER)).json()
    assert OWNER not in str(seen) and CO_OWNER not in str(seen)            # no owner id reaches the provider


def test_only_parties_act_and_the_provider_never_approves_their_own_offer(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = offer(client).json()
    assert accept_v(client, plan, uid=FARRIER).status_code == 403
    assert client.get(f"{BASE}/{plan['id']}", headers=h(STRANGER)).status_code == 404
    assert client.get(f"{BASE}/{plan['id']}", headers=h(OTHER_FARRIER)).status_code == 404
    assert offer(client, uid=OTHER_FARRIER).status_code in (403, 404)       # no access to the horse
    assert offer(client, uid=OWNER).status_code == 403


def test_a_horse_with_no_adult_owner_gets_no_plan(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    assert offer(client, horse="sp-h2").status_code == 409


NO_SERVICE = {k: v for k, v in TERMS.items() if k != "service"}


@pytest.mark.parametrize("terms", [{**TERMS, "cadence": "fortnightly"}, {**TERMS, "price_cents": -1},
                                   {**TERMS, "category": "plumber"}, NO_SERVICE])
def test_the_plan_terms_are_checked(client, isolated_app_database, enabled, terms):
    seed(isolated_app_database)
    assert offer(client, terms=terms).status_code == 422


def test_a_guided_change_is_compared_and_needs_the_other_side(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    changed = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(30)})
    assert changed.status_code == 200, changed.text
    cmp = client.get(f"{BASE}/{plan['id']}/versions/2/compare", headers=h(OWNER)).json()
    assert cmp["changed"] == {"price_cents": {"from": 9000, "to": 9900}}       # the term carried forward
    assert accept_v(client, changed.json(), 2, uid=FARRIER).status_code == 403
    assert accept_v(client, changed.json(), 2, uid=CO_OWNER).status_code == 200   # any one owner decides


def test_month_to_month_continuation_is_disclosed_and_ending_honours_notice(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9500, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), **cont).json()).json()   # in force today
    assert plan["versions"][0]["continuation_terms"] == cont["continuation_terms"]
    bad = offer(client, continuation="month_to_month", continuation_terms={"price_cents": 9500})
    assert bad.status_code == 422                                              # its notice must be disclosed
    ended = client.post(f"{BASE}/{plan['id']}/end", headers=h(OWNER))
    assert ended.status_code == 200 and ended.json()["end_decisions"][0]["side"] == "owner"


def test_a_pause_states_its_effects_and_waits_for_the_other_side(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    body = {"starts_on": day(20), "expected_return_on": day(50),
            "effects": {"charges": "paused", "visits": "skipped"}}
    assert client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER),
                       json={**body, "effects": {"charges": "paused"}}).status_code == 422
    made = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body)
    assert made.status_code == 200, made.text
    pause = made.json()["pauses"][0]
    assert pause["proposed_side"] == "owner" and pause["status"] == "proposed"
    url = f"{BASE}/{plan['id']}/pauses/{pause['id']}/decision"
    assert client.post(url, headers=h(CO_OWNER), json={"accept": True,
                                                       "effects_hash": pause["effects_hash"]}).status_code == 403
    took = client.post(url, headers=h(FARRIER), json={"accept": True, "effects_hash": pause["effects_hash"]})
    assert took.status_code == 200 and took.json()["pauses"][0]["status"] == "accepted"


def test_a_sold_horse_or_lost_access_ends_a_partys_standing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    assert client.get(f"{BASE}/{plan['id']}", headers=h(OWNER)).status_code == 404
    assert client.get("/api/me/service-plans", headers=h(OWNER)).json()["items"] == []
    assert client.get(f"{BASE}/{plan['id']}", headers=h(STRANGER)).status_code == 404   # never asked
    db.horse_provider_assignments.update_many({}, {"$set": {"status": "revoked"}})
    assert client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER)).status_code == 404


def test_each_write_is_audited(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    actions = {r["action"] for r in db.audit_log.find({"resource_id": plan["id"]})}
    assert {"provider_service_plan.offered", "provider_service_plan.accepted"} <= actions


def test_the_provider_list_is_checked_live_too(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horse_provider_assignments.update_one({"horse_id": "sp-h1"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/service-provider/service-plans", headers=h(FARRIER)).json()["items"] == []
    assert plan["id"]


def test_notices_go_only_to_who_can_act_now(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()
    db.notifications.delete_many({})
    db.horse_provider_assignments.update_one({"horse_id": "sp-h1"}, {"$set": {"status": "revoked"}})
    body = {"starts_on": day(20), "expected_return_on": day(50),
            "effects": {"charges": "paused", "visits": "skipped"}}
    assert client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body).status_code == 200
    assert db.notifications.count_documents({"user_id": FARRIER}) == 0       # no longer reaches the horse


def test_a_sale_ends_the_plan_and_tells_the_provider_once(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # founder, 28 Oct: terminated on sale, provider told
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    db.notifications.delete_many({})
    seen = client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER)).json()
    assert seen["status"]["state"] == "ended" and seen["status"]["ended_reason"] == "horse_sold"
    client.get("/api/service-provider/service-plans", headers=h(FARRIER))   # a second look tells nobody again
    told = list(db.notifications.find({"event_type": "provider_service_plan.ended_by_sale"}))
    assert [n["user_id"] for n in told] == [FARRIER] and "offer the new owner a new plan" in told[0]["summary"]
    blocked = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(30)})
    assert blocked.status_code == 409 and "sold" in blocked.json()["detail"]
    assert db.notifications.count_documents({"user_id": {"$in": [OWNER, CO_OWNER]}}) == 0
    fresh = offer(client)                                                      # a fresh plan the new owner accepts
    assert fresh.status_code == 201 and accept_v(client, fresh.json(), uid=STRANGER).status_code == 200


@pytest.mark.parametrize("terms", [{**TERMS, "category": "vet"}, {**TERMS, "blob": "x" * 100},
                                   {**TERMS, "cancellation_fee_cents": 5000}])
def test_a_plan_carries_only_listed_terms_in_a_category_the_provider_has(
        client, isolated_app_database, enabled, terms):
    seed(isolated_app_database)
    assert offer(client, terms=terms).status_code == 422


def test_a_change_keeps_the_plans_category(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_provider_assignments.insert_one({"id": "sp-a-vet", "horse_id": "sp-h1", "barn_id": BARN,
                                              "provider_user_id": FARRIER, "status": "active", "category": "vet"})
    plan = accept_v(client, offer(client).json()).json()
    moved = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                        json={"terms": {**TERMS, "category": "vet"}, "effective_from": day(30)})
    assert moved.status_code == 422


def test_a_reduced_charge_states_its_price(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    body = {"starts_on": day(20), "expected_return_on": day(50),
            "effects": {"charges": "reduced", "visits": "skipped"}}
    assert client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body).status_code == 422
    body["effects"]["reduced_price_cents"] = 4500
    assert client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body).status_code == 200


# --- Q10 (approved 28 Dec 2026): a reduced charge is lower than the plan's price on the pause's start date -------

NOT_BELOW = "A reduced charge must be lower than the plan's price when the pause starts."
NO_LONGER_BELOW = ("The plan's price when this pause starts is no longer above its reduced charge. "
                   "Decline this pause, then propose a new one with a lower reduced charge.")


def reduced(start, back, cents):
    return {"starts_on": day(start), "expected_return_on": day(back),
            "effects": {"charges": "reduced", "visits": "skipped", "reduced_price_cents": cents}}


def untouched(db, plan_id):
    """What a refused pause write leaves as it was: the plan (its pauses and revision), the notices and the audit."""
    return (db.provider_service_plans.find_one({"id": plan_id}, {"_id": 0}), db.notifications.count_documents({}),
            db.audit_log.count_documents({}))


def test_a_reduced_charge_as_high_as_the_price_is_refused_and_one_cent_lower_is_agreed(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()                         # 9000 from day 7
    before = untouched(db, plan["id"])
    for cents in (9000, 9001):
        refused = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(20, 50, cents))
        assert refused.status_code == 422 and refused.json()["detail"] == NOT_BELOW
    assert untouched(db, plan["id"]) == before                                   # nothing written, nobody told
    made = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(20, 50, 8999))
    assert made.status_code == 200, made.text
    pause = made.json()["pauses"][0]
    assert pause["effects"]["reduced_price_cents"] == 8999
    agreed = client.post(f"{BASE}/{plan['id']}/pauses/{pause['id']}/decision", headers=h(FARRIER),
                         json={"accept": True, "effects_hash": pause["effects_hash"]})
    assert agreed.status_code == 200 and agreed.json()["pauses"][0]["status"] == "accepted"


def test_the_price_checked_is_the_one_in_force_on_the_pause_start_date(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()   # 9000 from today
    raised = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                         json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(30)})
    assert raised.status_code == 200, raised.text
    assert accept_v(client, raised.json(), number=2).status_code == 200           # 9900 from day 30
    early = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(10, 20, 9500))
    assert early.status_code == 422 and early.json()["detail"] == NOT_BELOW       # 9000 governs day 10
    later = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(35, 50, 9500))
    assert later.status_code == 200, later.text                                  # 9900 governs day 35, not today's 9000


def test_in_a_month_to_month_continuation_the_continuation_price_is_checked(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 7000, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30), **cont).json()).json()
    refused = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(40, 60, 8000))
    assert refused.status_code == 422 and refused.json()["detail"] == NOT_BELOW   # below 9000, not below 7000
    assert billing(db, plan["id"], day(40))["price_cents"] == 7000               # the price the check used bills
    made = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(40, 60, 6999))
    assert made.status_code == 200, made.text


def test_days_a_pause_added_to_the_term_move_when_the_continuation_price_applies():
    from core import provider_service_plans as sp
    term = {"number": 1, "status": "accepted", "effective_from": "2027-01-01", "ends_on": "2027-01-31",
            "continuation": "month_to_month", "terms": dict(TERMS),
            "continuation_terms": {"price_cents": 7000, "notice_days": 30}}
    returned = {"id": "pause_a", "status": "returned", "version": 1, "starts_on": "2027-01-05",
                "expected_return_on": "2027-01-10", "returned_on": "2027-01-10", "end_date_effect_days": 10,
                "effects": {"charges": "paused", "visits": "skipped"}}
    plan = {"id": "plan_a", "versions": [term], "pauses": [returned]}
    assert sp._price_on(plan, term, "2027-02-10") == 9000                       # the term now ends 10 Feb
    assert sp._price_on(plan, term, "2027-02-11") == 7000
    pause = {"starts_on": "2027-02-10", "effects": {"charges": "reduced", "visits": "skipped",
                                                    "reduced_price_cents": 8000}}
    assert sp._reduced_not_below(plan, pause) is False
    assert sp._reduced_not_below(plan, {**pause, "starts_on": "2027-02-11"}) is True


def test_accepting_a_pause_checks_its_reduced_charge_against_the_price_again(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()   # 9000 from today
    pause = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=reduced(20, 50, 8500)).json()["pauses"][0]
    lowered = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": {**TERMS, "price_cents": 8500}, "effective_from": day(10)})
    assert accept_v(client, lowered.json(), number=2).status_code == 200          # 8500 from day 10, while it waits
    before = untouched(db, plan["id"])
    decide = f"{BASE}/{plan['id']}/pauses/{pause['id']}/decision"
    refused = client.post(decide, headers=h(FARRIER), json={"accept": True, "effects_hash": pause["effects_hash"]})
    assert refused.status_code == 409 and refused.json()["detail"] == NO_LONGER_BELOW
    assert untouched(db, plan["id"]) == before
    declined = client.post(decide, headers=h(FARRIER), json={"accept": False, "effects_hash": pause["effects_hash"]})
    assert declined.status_code == 200 and declined.json()["pauses"][0]["status"] == "declined"


def test_the_refusal_for_a_horse_with_no_adult_owner_says_nothing_about_ages(
        client, isolated_app_database, enabled):
    seed(isolated_app_database)
    got = offer(client, horse="sp-h2")
    assert got.status_code == 409 and "adult" not in got.json()["detail"] and "minor" not in got.json()["detail"]


def test_the_audit_names_the_version_and_the_terms_accepted(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = offer(client).json()
    accept_v(client, plan)
    row = db.audit_log.find_one({"action": "provider_service_plan.accepted", "resource_id": plan["id"]})
    assert row["metadata"]["version"] == 1 and row["metadata"]["terms_ref"] == plan["versions"][0]["terms_hash"]


def test_a_change_notifies_only_the_asked_owners_who_still_own_the_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"secondary_owner_ids": []}})   # the co-owner sold their share
    db.notifications.delete_many({})
    assert client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                       json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(30)}).status_code == 200
    assert sorted(n["user_id"] for n in db.notifications.find({})) == [OWNER]


@pytest.mark.parametrize("grant_category,role,allowed,refused", [
    ("chiropractor", "service_provider", ["body_worker", "rehab"], ["farrier", "vet", "other"]),
    ("massage", "service_provider", ["body_worker"], ["vet"]),
    # No category: the role's. provider_access already refuses a farrier or vet any uncategorised row.
    (None, "service_provider", ["other"], ["farrier", "vet"]),
    ("dentist", "service_provider", ["other"], ["vet", "body_worker"]),
])
def test_real_access_categories_map_onto_plan_categories(
        client, isolated_app_database, enabled, grant_category, role, allowed, refused):
    db = seed(isolated_app_database)   # the monthly chiropractic plan A25 names can be offered
    db.users.update_one({"id": FARRIER}, {"$set": {"role": role}})
    db.horse_provider_assignments.update_one({"horse_id": "sp-h1"}, {"$set": {"category": grant_category}})
    ROLES[FARRIER] = role
    try:
        for category in allowed:
            assert offer(client, terms={**TERMS, "category": category}).status_code == 201, category
        for category in refused:
            assert offer(client, terms={**TERMS, "category": category}).status_code == 422, category
    finally:
        ROLES[FARRIER] = "farrier"


def test_a_stranger_learns_nothing_from_a_change_attempt(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = offer(client).json()
    for category in ("farrier", "vet"):
        got = client.post(f"{BASE}/{plan['id']}/versions", headers=h(STRANGER),
                          json={"terms": {**TERMS, "category": category}, "effective_from": day(30)})
        assert got.status_code == 404


def test_after_a_barn_move_a_stale_grant_neither_lists_nor_hears(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"barn_id": "sp-elsewhere"}})
    assert client.get("/api/service-provider/service-plans", headers=h(FARRIER)).json()["items"] == []
    db.notifications.delete_many({})
    body = {"starts_on": day(20), "expected_return_on": day(50),
            "effects": {"charges": "paused", "visits": "skipped"}}
    client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body)
    assert db.notifications.count_documents({"user_id": FARRIER}) == 0


def test_own_specialty_only_a_farrier_cannot_offer_other(client, isolated_app_database, enabled):
    seed(isolated_app_database)   # founder, 28 Oct
    assert offer(client, terms={**TERMS, "category": "other"}).status_code == 422


def test_without_reach_or_with_the_setting_off_the_notice_only_says_it_ended(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    put = client.put("/api/service-provider/service-plans/settings", headers=h(FARRIER),
                     json={"offer_to_new_owners": False, "new_owner_range_miles": 40})
    assert put.status_code == 200 and put.json()["new_owner_range_miles"] == 40
    assert "Not yet applied" in put.json()["range_note"]
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER))
    note = db.notifications.find_one({"event_type": "provider_service_plan.ended_by_sale"})
    assert "offer the new owner" not in note["summary"]


def test_settings_default_and_are_checked(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    got = client.get("/api/service-provider/service-plans/settings", headers=h(FARRIER)).json()
    assert got["offer_to_new_owners"] is True and got["new_owner_range_miles"] == 75
    assert client.put("/api/service-provider/service-plans/settings", headers=h(FARRIER),
                      json={"offer_to_new_owners": True, "new_owner_range_miles": 0}).status_code == 422
    assert client.get("/api/service-provider/service-plans/settings", headers=h(OWNER)).status_code == 403


def test_a_partial_sale_keeps_the_plan(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"secondary_owner_ids": []}})
    assert client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER)).json()["terminated"] is None


# --- Finance's read (founder, 28 Oct: an agreed plan drives the provider's recurring invoices) -----------

def billing(db, plan_id, on):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_service_plans as sp

    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await sp.billing_terms(client[db.name], plan_id, on)
        finally:
            client.close()
    return asyncio.run(go())


def ids(db, on):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_service_plans as sp

    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await sp.billable_plan_ids(client[db.name], on)
        finally:
            client.close()
    return asyncio.run(go())


def test_billing_terms_for_an_agreed_plan(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = offer(client, effective_from=day(0)).json()
    assert billing(db, plan["id"], day(1)) is None                              # not agreed yet
    accept_v(client, plan)
    terms = billing(db, plan["id"], day(1))
    assert terms["state"] == "active" and terms["price_cents"] == 9000 and terms["cadence"] == "every_6_weeks"
    assert terms["anchor"] == day(0) and terms["owner_user_id"] == OWNER and terms["payer_user_id"] == OWNER
    assert terms["provider_user_id"] == FARRIER and terms["terms_ref"] == plan["versions"][0]["terms_hash"]
    assert terms["pause"] is None and ids(db, day(1)) == [plan["id"]]
    assert billing(db, plan["id"], day(400)) is None                            # ended with no continuation


def test_billing_terms_in_continuation_and_pause(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9500, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30), **cont).json()).json()
    later = billing(db, plan["id"], day(45))
    assert later["state"] == "continuing" and later["price_cents"] == 9500 and later["anchor"] == day(31)
    body = {"starts_on": day(5), "expected_return_on": day(20),
            "effects": {"charges": "reduced", "visits": "skipped", "reduced_price_cents": 4000}}
    made = client.post(f"{BASE}/{plan['id']}/pauses", headers=h(OWNER), json=body).json()
    p = made["pauses"][0]
    client.post(f"{BASE}/{plan['id']}/pauses/{p['id']}/decision", headers=h(FARRIER),
                json={"accept": True, "effects_hash": p["effects_hash"]})
    paused = billing(db, plan["id"], day(10))
    assert paused["state"] == "paused" and paused["pause"]["charges"] == "reduced"
    assert paused["pause"]["reduced_price_cents"] == 4000 and paused["pause"]["starts_on"] == day(5)


def test_nothing_bills_after_a_sale_or_once_the_provider_no_longer_reaches(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()
    db.horse_provider_assignments.update_one({"horse_id": "sp-h1"}, {"$set": {"status": "revoked"}})
    assert billing(db, plan["id"], day(1)) is None
    db.horse_provider_assignments.update_one({"horse_id": "sp-h1"}, {"$set": {"status": "active"}})
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    assert billing(db, plan["id"], day(1)) is None
    client.get(f"{BASE}/{plan['id']}", headers=h(FARRIER))                    # records the end
    assert ids(db, day(1)) == []


def test_the_payer_is_an_asked_owner_who_still_owns_the_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()   # OWNER accepted
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": CO_OWNER, "secondary_owner_ids": []}})
    assert billing(db, plan["id"], day(1))["owner_user_id"] == CO_OWNER


def _run(coro_fn):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await coro_fn(client)
        finally:
            client.close()
    return asyncio.run(go())


def test_notice_given_while_continuing_still_bills_the_continuation(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9500, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30), **cont).json()).json()
    from core import agreement_lifecycle as al
    stored = db.provider_service_plans.find_one({"id": plan["id"]}, {"_id": 0})
    ended = al.end_on_agreed_date(sp_subject(), stored, by=OWNER, today=day(45))   # notice during continuation
    db.provider_service_plans.update_one({"id": plan["id"]}, {"$set": {"end_decisions": ended["end_decisions"]}})
    terms = billing(db, plan["id"], day(80))
    assert terms["state"] == "ending_soon" and terms["price_cents"] == 9500 and terms["anchor"] == day(31)


def sp_subject():
    from core import provider_service_plans as sp
    return sp.SUBJECT


def test_a_mid_term_price_change_keeps_the_billing_anchor(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0)).json()).json()
    changed = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(20)}).json()
    accept_v(client, changed, 2)
    later = billing(db, plan["id"], day(25))
    assert later["price_cents"] == 9900 and later["anchor"] == day(0)            # same period chain
    recadenced = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                             json={"terms": {**TERMS, "price_cents": 9900, "cadence": "monthly"},
                                   "effective_from": day(40)}).json()
    accept_v(client, recadenced, 3)
    assert billing(db, plan["id"], day(45))["anchor"] == day(40)                  # a new cadence re-anchors


def test_while_continuing_the_term_price_cannot_change(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9500, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30), **cont).json()).json()
    db.provider_service_plans.update_one({"id": plan["id"]}, {"$set": {"versions.0.ends_on": day(-1)}})   # now past
    bad = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                      json={"terms": {**TERMS, "price_cents": 9900}, "effective_from": day(5)})
    assert bad.status_code == 422 and "continuation_terms" in bad.json()["detail"]


def test_a_missing_horse_is_never_taken_for_a_sale_and_strangers_trigger_nothing(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    assert client.get(f"{BASE}/{plan['id']}", headers=h(OTHER_FARRIER)).status_code == 404
    assert db.provider_service_plans.find_one({"id": plan["id"]}).get("terminated") is None
    db.horses.delete_one({"id": "sp-h1"})
    from core import provider_service_plans as sp
    assert _run(lambda c: sp.end_sold_plans(c[db.name]))["ended"] == 0


def test_the_hourly_sweep_ends_sold_plans_and_tells_the_provider(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client).json()).json()
    db.horses.update_one({"id": "sp-h1"}, {"$set": {"owner_id": STRANGER, "secondary_owner_ids": []}})
    db.notifications.delete_many({})
    from core import provider_service_plans as sp
    assert _run(lambda c: sp.end_sold_plans(c[db.name])) == {"checked": 1, "ended": 1}
    assert db.provider_service_plans.find_one({"id": plan["id"]})["terminated"]["reason"] == "horse_sold"
    assert db.notifications.count_documents({"user_id": FARRIER,
                                             "event_type": "provider_service_plan.ended_by_sale"}) == 1


def test_a_bodyworker_on_a_ledger_grant_offers_their_specialty(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": FARRIER}, {"$set": {"role": "service_provider", "provider_type": "bodyworker"}})
    db.horse_provider_assignments.delete_many({"horse_id": "sp-h1"})
    db.horse_access_grants.insert_one({
        "id": "sp-g1", "barn_id": BARN, "horse_id": "sp-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": FARRIER, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": [], "ends_at": None, "starts_at": "2026-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00"})
    ROLES[FARRIER] = "service_provider"
    try:
        assert offer(client, terms={**TERMS, "category": "body_worker"}).status_code == 201
        assert offer(client, terms={**TERMS, "category": "other"}).status_code == 422
    finally:
        ROLES[FARRIER] = "farrier"


def test_a_renewal_after_a_lapse_starts_its_own_billing_chain(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30)).json()).json()
    renewed = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": TERMS, "effective_from": day(60), "ends_on": day(240)}).json()
    accept_v(client, renewed, 2)
    assert billing(db, plan["id"], day(45)) is None                              # the gap bills nothing
    after = billing(db, plan["id"], day(65))
    assert after["anchor"] == day(60) and after["term_ends_on"] == day(240)


def test_a_renewal_made_while_continuing_keeps_the_continuations_chain(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cont = {"continuation": "month_to_month", "continuation_terms": {"price_cents": 9000, "notice_days": 30}}
    plan = accept_v(client, offer(client, effective_from=day(0), ends_on=day(30), **cont).json()).json()
    during = billing(db, plan["id"], day(50))
    assert during["anchor"] == day(31)
    db.provider_service_plans.update_one({"id": plan["id"]}, {"$set": {             # as if agreed months ago
        "versions.0.effective_from": day(-100), "versions.0.ends_on": day(-40)}})
    renewed = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": TERMS, "effective_from": day(10), "ends_on": day(120),
                                "continuation": None})
    assert renewed.status_code == 200, renewed.text
    accept_v(client, renewed.json(), 2)
    assert billing(db, plan["id"], day(15))["anchor"] == day(-39)               # the continuation's own start


def test_a_back_to_back_renewal_starts_its_own_chain_whenever_it_is_accepted(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)   # Finance clips the last term period at term_ends_on; the renewal bills on
    monthly = {**TERMS, "cadence": "monthly"}
    plan = accept_v(client, offer(client, terms=monthly, effective_from=day(0), ends_on=day(30)).json()).json()
    assert billing(db, plan["id"], day(29))["term_ends_on"] == day(30)
    renewed = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                          json={"terms": monthly, "effective_from": day(31), "ends_on": day(200)}).json()
    accept_v(client, renewed, 2)                                                  # after the last period began
    after = billing(db, plan["id"], day(31))
    assert after["anchor"] == day(31) and after["version"] == 2
    mid = client.post(f"{BASE}/{plan['id']}/versions", headers=h(FARRIER),
                      json={"terms": {**monthly, "price_cents": 9900}, "effective_from": day(60)}).json()
    accept_v(client, mid, 3)
    assert billing(db, plan["id"], day(65))["anchor"] == day(31)                 # a mid-term change keeps it


def test_an_offer_sent_again_under_its_operation_id_makes_one_plan_and_one_notice(
        client, isolated_app_database, enabled):
    # A lost answer is sent again with the same operation_id: the plan already made comes back, as the first answer
    # gave it, and no owner is told twice. The same id with other terms names another offer, so it is refused.
    db = seed(isolated_app_database)
    first = offer(client, operation_id="sp-offer-retry-1")
    again = offer(client, operation_id="sp-offer-retry-1")
    assert first.status_code == again.status_code == 201, again.text
    assert again.json() == first.json()
    assert db.provider_service_plans.count_documents({}) == 1
    assert db.notifications.count_documents({"event_type": "provider_service_plan.offered"}) == 2   # each owner, once
    assert db.audit_log.count_documents({"resource_id": first.json()["id"],
                                         "action": "provider_service_plan.offered"}) == 1
    other = offer(client, operation_id="sp-offer-retry-1", ends_on=day(200))
    assert other.status_code == 409 and other.json()["detail"] == "That operation_id names another offer."
    assert db.provider_service_plans.count_documents({}) == 1


def test_a_refused_offer_makes_nothing_and_a_new_operation_id_offers_afresh(client, no_plan_indexes, enabled):
    db = seed(no_plan_indexes)
    refused = offer(client, operation_id="sp-offer-bad-1", terms={**TERMS, "price_cents": -5})
    assert refused.status_code == 422 and db.provider_service_plans.count_documents({}) == 0
    made = offer(client, operation_id="sp-offer-good-1")
    assert made.status_code == 201 and db.provider_service_plans.count_documents({}) == 1
    assert db.provider_service_plans.find_one({})["operation_id"] == "sp-offer-good-1"
    # The operation_id index holds only plans offered with one. A sparse index would hold every plan, since
    # offeror_id is always there, and two offers with no operation_id from the same provider would collide.
    operation = db.provider_service_plans.index_information()["provider_service_plans_operation"]
    assert operation.get("unique") is True and "sparse" not in operation
    assert operation.get("partialFilterExpression") == {"operation_id": {"$type": "string"}}
    # Offers with no operation_id (an older copy of the app) still make a plan each, as before.
    assert offer(client).status_code == offer(client).status_code == 201
    assert db.provider_service_plans.count_documents({}) == 3
    assert offer(client, operation_id="short").status_code == 422
