"""FF-46-R007 S3: a provider plan's end offers a linked service-ending wrap-up, the plan's own provider may open
one, and the provider reads only their own case (core/provider_service_plans.py with core/horse_stays.py), behind
PROVIDER_FEATURES=service_ending_wrapup together with HLC_FEATURES=service_ending_links.

Founder T-Q1, 22 Nov 2026 10:55:28Z: "T-Q1 yes, offered but never opened by itself".
Lead rulings, 22 Nov 2026:
- "the professional whose service is ending, for their own engagement only (... the provider for their plan),
  plus barn management. Never a different professional."
- "A provider's read of a case: only the service-ending case for their own plan, and only the fields about their
  service (its stage, dates and their checklist items). Never the horse's other stages, other professionals'
  items, the owner's notes or the barn's internal notes. It sits inside the owner's FD-27 grant."
Real application, normal JWT, test DB."""
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "sw-barn"
FARRIER, OTHER, OWNER, MANAGER, GROOM = "sw-farrier", "sw-farrier-2", "sw-owner", "sw-mgr", "sw-groom"
ROLES = {FARRIER: "farrier", OTHER: "farrier", OWNER: "horse_owner", MANAGER: "barn_manager", GROOM: "groom"}
ON = {"PROVIDER_FEATURES": "service_plans,service_ending_wrapup", "HLC_FEATURES": "arrivals,service_ending_links"}
OFFERED = "provider_service_plan.wrap_up_offered"
TERMS = {"service": "Trim and balance", "category": "farrier", "price_cents": 9000, "cadence": "every_6_weeks"}
# What a provider's read may carry, and nothing else (lead, 22 Nov 2026; on S3, 23 Nov: no checklist item names a
# provider, so the read carries none, and the owner's and management's own items are not theirs to see).
PROVIDER_KEYS = {"id", "kind", "departure_type", "status", "stage", "planned_date", "service_ended_on",
                 "engagement"}
ITEM_KEYS = ("records_handoff", "belongings_gathered", "care_handoff", "training_handoff", "access_review",
             "financial_followup", "departure_confirmed", "space_released", "space_cleaned", "space_ready",
             "follow_up_reviewed")
NOT_THEIRS = "Only the plan's own provider can read its wrap-up."


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def day(n):
    return (datetime.now(timezone.utc).date() + timedelta(days=n)).isoformat()


def switches(monkeypatch, provider="service_plans,service_ending_wrapup", hlc="arrivals,service_ending_links"):
    monkeypatch.setenv("PROVIDER_FEATURES", provider)
    monkeypatch.setenv("HLC_FEATURES", hlc)


@pytest.fixture
def enabled(monkeypatch):
    switches(monkeypatch)


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Wrap Barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([{"id": "sw-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "sw-h2", "barn_id": BARN, "name": "Cody", "owner_id": OWNER}])
    db.horse_provider_assignments.insert_many(
        [{"id": f"sw-a-{h}", "horse_id": h, "barn_id": BARN, "provider_user_id": FARRIER, "status": "active",
          "category": "farrier"} for h in ("sw-h1", "sw-h2")]
        + [{"id": "sw-a-other", "horse_id": "sw-h1", "barn_id": BARN, "provider_user_id": OTHER, "status": "active",
            "category": "farrier"}])
    return db


def agreed_plan(client, horse="sw-h1"):
    made = client.post("/api/service-provider/service-plans", headers=h(FARRIER), json={
        "horse_id": horse, "terms": TERMS, "effective_from": day(0), "ends_on": day(90)})
    assert made.status_code == 201, made.text
    plan = made.json()
    version = plan["versions"][0]
    accepted = client.post(f"/api/service-plans/{plan['id']}/versions/1/decision", headers=h(OWNER),
                           json={"accept": True, "terms_hash": version["terms_hash"]})
    assert accepted.status_code == 200, accepted.text
    return accepted.json()


def end(client, plan, uid=FARRIER):
    return client.post(f"/api/service-plans/{plan['id']}/end", headers=h(uid))


def open_ending(client, plan, uid=FARRIER, rid="sw-open-0001", horse="sw-h1", **extra):
    body = {"horse_id": horse, "kind": "departure", "request_id": rid, "departure_type": "service_ending",
            "planned_date": day(30), "engagement": {"kind": "provider_service_plan", "id": plan["id"]}, **extra}
    return client.post("/api/horse-stays", headers=h(uid), json=body)


def read(client, plan, uid=FARRIER):
    return client.get(f"/api/service-plans/{plan['id']}/wrap-up", headers=h(uid))


def offers(db):
    return sorted(n["user_id"] for n in db.notifications.find({"event_type": OFFERED}, {"_id": 0}))


# ---- the offer (T-Q1) ----------------------------------------------------------------------------------------

def test_a_plans_end_offers_the_wrap_up_to_the_owner_side_and_management_and_opens_nothing(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    ended = end(client, plan)
    assert ended.status_code == 200, ended.text
    assert offers(db) == sorted([OWNER, MANAGER])                 # not the groom, nor any provider
    note = db.notifications.find_one({"event_type": OFFERED, "user_id": OWNER}, {"_id": 0})
    ends_on = ended.json()["end_decisions"][-1]["ends_on"]
    assert ends_on in note["summary"] and "Bella" in note["summary"]
    assert db.horse_stays.count_documents({}) == 0                # offered, never opened by itself


def test_the_owner_who_ends_the_plan_is_offered_too(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert end(client, plan, uid=OWNER).status_code == 200
    assert offers(db) == sorted([OWNER, MANAGER])
    assert db.horse_stays.count_documents({}) == 0


@pytest.mark.parametrize("provider, hlc", [("service_plans", "arrivals,service_ending_links"),
                                           ("service_plans,service_ending_wrapup", "arrivals")],
                         ids=["wrapup-off", "links-off"])
def test_no_offer_unless_both_switches_are_on(client, isolated_app_database, monkeypatch, provider, hlc):
    switches(monkeypatch, provider=provider, hlc=hlc)
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert end(client, plan).status_code == 200                   # the plan's end itself is unchanged
    assert offers(db) == []


def test_a_sale_ending_offers_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    db.horses.update_one({"id": "sw-h1"}, {"$set": {"owner_id": "sw-someone-else"}})
    seen = client.get(f"/api/service-plans/{plan['id']}", headers=h(FARRIER)).json()
    assert seen["status"]["ended_reason"] == "horse_sold"
    assert offers(db) == [] and db.horse_stays.count_documents({}) == 0


def _end_again(monkeypatch):
    """Run the plan's end once more for the end already recorded, as an overlapping call would: the change itself is
    a no-op here, so only the offer runs again."""
    from core import provider_service_plans as sp

    async def unchanged(db, user, plan_id, change, event=None, summary=None):
        return sp.view(await sp._load(db, plan_id))
    monkeypatch.setattr(sp, "_apply", unchanged)


def test_an_offer_run_again_for_the_same_end_writes_nothing(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert end(client, plan).status_code == 200
    assert offers(db) == sorted([OWNER, MANAGER])
    _end_again(monkeypatch)
    assert end(client, plan).status_code == 200
    assert offers(db) == sorted([OWNER, MANAGER])                 # one each, however often it runs


def test_an_offer_run_again_after_a_sale_writes_nothing(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert end(client, plan).status_code == 200
    db.notifications.delete_many({})
    db.provider_service_plans.update_one({"id": plan["id"]}, {"$set": {"terminated": {"reason": "horse_sold"}}})
    _end_again(monkeypatch)
    assert end(client, plan).status_code == 200
    assert offers(db) == []


def test_a_failed_offer_never_fails_the_plans_end(client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    from core import in_app_notices
    real = in_app_notices.insert_one

    async def failing(db_, doc, *args, **kwargs):
        if doc.get("event_type") == OFFERED:
            raise RuntimeError("notice store down")
        return await real(db_, doc, *args, **kwargs)
    monkeypatch.setattr(in_app_notices, "insert_one", failing)
    ended = end(client, plan)
    assert ended.status_code == 200, ended.text
    assert ended.json()["end_decisions"] and offers(db) == []


# ---- the provider's opener (lead ruling) ---------------------------------------------------------------------

def test_the_plans_provider_opens_a_service_ending_linked_to_their_plan(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    made = open_ending(client, plan)
    assert made.status_code == 200, made.text
    assert set(made.json()) == PROVIDER_KEYS                      # they get back only their own read
    stored = db.horse_stays.find_one({}, {"_id": 0})
    assert stored["engagement"] == {"kind": "provider_service_plan", "id": plan["id"]}
    assert stored["opened_as"] == "provider" and stored["opened_type"] == "service_ending"
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": "horse_stay.opened"}, {"_id": 0}))
    assert told == sorted([OWNER, MANAGER])
    again = open_ending(client, plan)                             # a retry returns the case already opened
    assert again.status_code == 200 and again.json()["id"] == made.json()["id"]
    assert db.horse_stays.count_documents({}) == 1
    audited = db.audit_log.find_one({"action": "horse_stay.opened"}, {"_id": 0})
    assert audited["metadata"]["horse_id"] == "sw-h1" and audited["metadata"]["kind"] == "departure"


def test_opening_again_under_a_new_request_returns_their_own_wrap_up(client, isolated_app_database, enabled):
    """Two tabs, or a resend after a lost answer: their wrap-up for this plan is theirs to see (HLC review)."""
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    first = open_ending(client, plan).json()
    again = open_ending(client, plan, rid="sw-open-0009")
    assert again.status_code == 200, again.text
    assert again.json() == first and db.horse_stays.count_documents({}) == 1


def test_a_second_request_answered_with_their_wrap_up_replays_it_even_after_a_cancel(client, isolated_app_database,
                                                                                    enabled):
    """R1 opens A; R2 is answered with A. Once A is cancelled, a retry of R2 still answers with A and opens nothing
    (CodeRabbit)."""
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    first = open_ending(client, plan).json()
    second = open_ending(client, plan, rid="sw-open-0011")
    assert second.status_code == 200 and second.json()["id"] == first["id"]
    stay = client.get(f"/api/horse-stays/{first['id']}", headers=h(OWNER)).json()
    assert client.post(f"/api/horse-stays/{first['id']}/finish", headers=h(OWNER), json={
        "request_id": "sw-fin-0005", "version": stay["version"], "outcome": "cancelled", "reason": "x"}).status_code == 200
    retry = open_ending(client, plan, rid="sw-open-0011")
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == first["id"] and retry.json()["status"] == "cancelled"
    assert db.horse_stays.count_documents({}) == 1


def _cancel_as_owner(client, case_id, rid):
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(OWNER)).json()
    done = client.post(f"/api/horse-stays/{case_id}/finish", headers=h(OWNER), json={
        "request_id": rid, "version": stay["version"], "outcome": "cancelled", "reason": "x"})
    assert done.status_code == 200, done.text


def test_a_request_answered_with_their_wrap_up_is_not_reused_for_another_horse(client, isolated_app_database,
                                                                               enabled):
    """R2, answered with A on Bella, sent for a plan on Cody, is the same reused-id 409 as any request (CodeRabbit)."""
    db = seed(isolated_app_database)
    plan, other = agreed_plan(client), agreed_plan(client, horse="sw-h2")
    first = open_ending(client, plan).json()
    assert open_ending(client, plan, rid="sw-open-0012").json()["id"] == first["id"]
    reused = open_ending(client, other, rid="sw-open-0012", horse="sw-h2")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    assert db.horse_stays.count_documents({}) == 1
    assert open_ending(client, plan, rid="sw-open-0012").json()["id"] == first["id"]


def test_a_request_id_management_also_used_still_replays_the_providers_answer(client, isolated_app_database,
                                                                              enabled):
    """Another person's request with the same id never hides the provider's own answer (CodeRabbit)."""
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    theirs = client.post("/api/horse-stays", headers=h(MANAGER), json={
        "horse_id": "sw-h1", "kind": "departure", "request_id": "sw-shared-0001", "departure_type": "service_ending",
        "planned_date": day(30), "engagement": {"kind": "provider_service_plan", "id": plan["id"]}}).json()
    assert open_ending(client, plan, rid="sw-shared-0001").json()["id"] == theirs["id"]
    _cancel_as_owner(client, theirs["id"], "sw-fin-0006")
    retry = open_ending(client, plan, rid="sw-shared-0001")
    assert retry.status_code == 200 and retry.json()["id"] == theirs["id"]
    assert db.horse_stays.count_documents({}) == 1
    owners = client.post("/api/horse-stays", headers=h(OWNER), json={   # the provider's answer is theirs alone
        "horse_id": "sw-h1", "kind": "departure", "request_id": "sw-shared-0001", "departure_type": "temporary_absence",
        "planned_date": day(12), "destination": "A show"})
    assert owners.status_code == 200, owners.text
    assert owners.json()["id"] != theirs["id"] and db.horse_stays.count_documents({}) == 2


def test_a_request_answered_with_their_wrap_up_replays_it_however_long_the_case_runs(client, isolated_app_database,
                                                                                     enabled):
    """The answer outlives the case's bounded request log (HLC and CodeRabbit)."""
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    first = open_ending(client, plan).json()
    assert open_ending(client, plan, rid="sw-open-0013").json()["id"] == first["id"]
    later = [{"request_id": f"sw-later-{i:04d}", "op": "item", "by_user_id": MANAGER, "at": day(0)} for i in range(60)]
    db.horse_stays.update_one({"id": first["id"]}, {"$push": {"request_log": {"$each": later, "$slice": -50}}})
    _cancel_as_owner(client, first["id"], "sw-fin-0007")
    retry = open_ending(client, plan, rid="sw-open-0013")
    assert retry.status_code == 200 and retry.json()["id"] == first["id"]
    assert db.horse_stays.count_documents({}) == 1


def test_a_replay_returns_the_case_that_request_opened(client, isolated_app_database, enabled):
    """Not the plan's latest case: theirs was cancelled and management opened another for the same plan (HLC)."""
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    mine = open_ending(client, plan).json()
    stay = client.get(f"/api/horse-stays/{mine['id']}", headers=h(OWNER)).json()
    assert client.post(f"/api/horse-stays/{mine['id']}/finish", headers=h(OWNER), json={
        "request_id": "sw-fin-0004", "version": stay["version"], "outcome": "cancelled", "reason": "x"}).status_code == 200
    theirs = client.post("/api/horse-stays", headers=h(MANAGER), json={
        "horse_id": "sw-h1", "kind": "departure", "request_id": "sw-open-0010", "departure_type": "service_ending",
        "planned_date": day(40), "engagement": {"kind": "provider_service_plan", "id": plan["id"]}})
    assert theirs.status_code == 200, theirs.text
    replay = open_ending(client, plan)                            # the provider's first request, sent again
    assert replay.status_code == 200 and replay.json()["id"] == mine["id"]
    assert replay.json()["status"] == "cancelled" and db.horse_stays.count_documents({}) == 2


@pytest.mark.parametrize("why, code, detail", [("no-grant", 403, NOT_THEIRS), ("wrapup-off", 404, "Not found")])
def test_a_replay_is_checked_as_the_read_is(client, isolated_app_database, monkeypatch, why, code, detail):
    switches(monkeypatch)
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert open_ending(client, plan).status_code == 200
    if why == "no-grant":
        db.horse_provider_assignments.update_one({"id": "sw-a-sw-h1"}, {"$set": {"status": "revoked"}})
    else:
        switches(monkeypatch, provider="service_plans")
    replay = open_ending(client, plan)
    assert replay.status_code == code and replay.json()["detail"] == detail


def test_a_provider_never_learns_the_barn_has_another_departure_open(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    away = client.post("/api/horse-stays", headers=h(OWNER), json={
        "horse_id": "sw-h1", "kind": "departure", "request_id": "sw-away-0001", "departure_type": "temporary_absence",
        "planned_date": day(10), "destination": "A show"})
    assert away.status_code == 200, away.text
    made = open_ending(client, plan)
    assert made.status_code == 404 and made.json()["detail"] == "Horse not found"   # as any other miss
    assert db.horse_stays.count_documents({}) == 1


@pytest.mark.parametrize("miss", ["other-provider", "other-horse", "not-agreed", "sold", "sold-unread", "moved-barn",
                                  "no-grant", "a-note", "a-destination", "a-transfer", "physical", "bad-kind",
                                  "wrapup-off", "links-off"])
def test_every_miss_by_a_provider_reads_as_it_does_today(client, isolated_app_database, monkeypatch, miss):
    switches(monkeypatch)
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    uid, extra, horse = FARRIER, {}, "sw-h1"
    if miss == "other-provider":
        uid = OTHER                                               # reaches the horse, but it isn't their plan
    elif miss == "other-horse":
        horse = "sw-h2"                                           # their plan, but for another horse
    elif miss == "not-agreed":
        plan = client.post("/api/service-provider/service-plans", headers=h(FARRIER), json={
            "horse_id": "sw-h2", "terms": TERMS, "effective_from": day(0), "ends_on": day(90)}).json()
        horse = "sw-h2"                                           # offered, not accepted
    elif miss == "sold":                                          # ended by a sale; the assignment still reaches it
        db.horses.update_one({"id": "sw-h1"}, {"$set": {"owner_id": "sw-someone-else"}})
        assert client.get(f"/api/service-plans/{plan['id']}", headers=h(FARRIER)).json()["terminated"]
    elif miss == "sold-unread":                                   # sold, and no one has looked at the plan since
        db.horses.update_one({"id": "sw-h1"}, {"$set": {"owner_id": "sw-someone-else"}})   # (CodeRabbit)
        assert not db.provider_service_plans.find_one({"id": plan["id"]}).get("terminated")
    elif miss == "moved-barn":                                    # a horse-level grant still reaches it at its new barn
        db.barns.insert_one({"id": "sw-barn-2", "name": "Next Barn", "status": "active"})
        db.horses.update_one({"id": "sw-h1"}, {"$set": {"barn_id": "sw-barn-2"}})
        db.horse_provider_assignments.update_one({"id": "sw-a-sw-h1"}, {"$unset": {"barn_id": ""}})
    elif miss == "no-grant":
        db.horse_provider_assignments.update_one({"id": "sw-a-sw-h1"}, {"$set": {"status": "revoked"}})
    elif miss == "a-note":
        extra = {"notice_reference": "Owner's private note"}
    elif miss == "a-destination":
        extra = {"destination": "Cedar Yard"}
    elif miss == "a-transfer":
        extra = {"transfer_id": "tr-1"}
    elif miss == "physical":
        extra = {"departure_type": "physical_departure"}
    elif miss == "bad-kind":
        extra = {"engagement": {"kind": "training_enrollment", "id": plan["id"]}}
    elif miss == "wrapup-off":
        switches(monkeypatch, provider="service_plans")
    elif miss == "links-off":
        switches(monkeypatch, hlc="arrivals")
    made = open_ending(client, plan, uid=uid, horse=horse, **extra)
    assert made.status_code == 404 and made.json()["detail"] == "Horse not found"   # as for any provider today
    assert db.horse_stays.count_documents({}) == 0


def test_the_owner_side_may_cancel_a_service_ending_the_provider_opened_and_the_provider_is_told(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    case_id = open_ending(client, plan).json()["id"]
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(OWNER)).json()
    assert stay["can_owner_cancel"] is True
    done = client.post(f"/api/horse-stays/{case_id}/finish", headers=h(OWNER), json={
        "request_id": "sw-fin-0001", "version": stay["version"], "outcome": "cancelled",
        "reason": "The plan continues after all"})
    assert done.status_code == 200, done.text
    told = [n["user_id"] for n in db.notifications.find({"event_type": "horse_stay.cancelled_by_owner"}, {"_id": 0})]
    assert told == [FARRIER]
    note = db.notifications.find_one({"event_type": "horse_stay.cancelled_by_owner"}, {"_id": 0})
    assert note["link"] == "/service-provider/service-plans"     # a page they can open, not the barn's checklist
    assert read(client, plan).json()["status"] == "cancelled"


@pytest.mark.parametrize("why", ["no-grant", "wrapup-off"])
def test_a_provider_who_may_no_longer_read_it_is_not_told_of_the_cancel(client, isolated_app_database,
                                                                        monkeypatch, why):
    switches(monkeypatch)
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    case_id = open_ending(client, plan).json()["id"]
    if why == "no-grant":
        db.horse_provider_assignments.update_one({"id": "sw-a-sw-h1"}, {"$set": {"status": "revoked"}})
    else:
        switches(monkeypatch, provider="service_plans")           # the owner's cancel itself needs only the link
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(OWNER)).json()
    done = client.post(f"/api/horse-stays/{case_id}/finish", headers=h(OWNER), json={
        "request_id": "sw-fin-0002", "version": stay["version"], "outcome": "cancelled", "reason": "x"})
    assert done.status_code == 200, done.text
    assert db.notifications.count_documents({"event_type": "horse_stay.cancelled_by_owner"}) == 0


def test_a_failed_look_at_the_provider_never_fails_the_owners_cancel(client, isolated_app_database, enabled,
                                                                     monkeypatch):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    case_id = open_ending(client, plan).json()["id"]
    from core import provider_service_plans as sp

    async def failing(*args, **kwargs):
        raise RuntimeError("grant store down")
    monkeypatch.setattr(sp, "provider_may_read", failing)
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(OWNER)).json()
    done = client.post(f"/api/horse-stays/{case_id}/finish", headers=h(OWNER), json={
        "request_id": "sw-fin-0003", "version": stay["version"], "outcome": "cancelled", "reason": "x"})
    assert done.status_code == 200, done.text                     # the cancel is saved, and says so
    assert db.horse_stays.find_one({"id": case_id})["status"] == "cancelled"


# ---- the provider's read (lead ruling) -----------------------------------------------------------------------

def test_the_provider_reads_only_the_fields_about_their_service(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    end(client, plan)
    made = client.post("/api/horse-stays", headers=h(MANAGER), json={   # management takes up the offer
        "horse_id": "sw-h1", "kind": "departure", "request_id": "sw-open-0002", "departure_type": "service_ending",
        "planned_date": day(30), "destination": "Cedar Yard", "notice_reference": "Owner's private note",
        "engagement": {"kind": "provider_service_plan", "id": plan["id"]}})
    assert made.status_code == 200, made.text
    case_id = made.json()["id"]
    item = client.post(f"/api/horse-stays/{case_id}/items/access_review", headers=h(MANAGER), json={
        "request_id": "sw-item-0001", "rev": 0, "status": "done", "note": "Barn internal: key fob returned"})
    assert item.status_code == 200, item.text
    seen = read(client, plan)
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert set(body) == PROVIDER_KEYS
    assert body == {"id": case_id, "kind": "departure", "departure_type": "service_ending", "status": "open",
                    "stage": "planned", "planned_date": day(30), "service_ended_on": None,
                    "engagement": {"kind": "provider_service_plan", "id": plan["id"]}}
    text = seen.text
    for private in ("Cedar Yard", "Owner's private note", "key fob", "items", *ITEM_KEYS, MANAGER, OWNER, "Bella"):
        assert private not in text                                # no notes, no checklist item, people or horse name
    just_now = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recorded = client.post(f"/api/horse-stays/{case_id}/departure", headers=h(MANAGER), json={
        "request_id": "sw-dep-0001", "actual_at": just_now})
    assert recorded.status_code == 200, recorded.text
    after = read(client, plan).json()
    assert after["stage"] == "service_ended" and after["service_ended_on"]


@pytest.mark.parametrize("who", ["other-provider", "no-grant", "owner", "manager"])
def test_no_one_else_reads_it_and_every_such_miss_is_the_same_403(client, isolated_app_database, enabled, who):
    db = seed(isolated_app_database)
    plan = agreed_plan(client)
    assert open_ending(client, plan).status_code == 200
    uid = {"other-provider": OTHER, "owner": OWNER, "manager": MANAGER}.get(who, FARRIER)
    if who == "no-grant":
        db.horse_provider_assignments.update_one({"id": "sw-a-sw-h1"}, {"$set": {"status": "revoked"}})
    seen = read(client, plan, uid=uid)
    assert seen.status_code == 403 and seen.json()["detail"] == NOT_THEIRS


@pytest.mark.parametrize("off", ["wrapup-off", "links-off"])
def test_the_read_is_not_there_while_a_switch_is_off(client, isolated_app_database, monkeypatch, off):
    switches(monkeypatch)
    seed(isolated_app_database)
    plan = agreed_plan(client)
    assert open_ending(client, plan).status_code == 200
    switches(monkeypatch, **({"provider": "service_plans"} if off == "wrapup-off" else {"hlc": "arrivals"}))
    seen = read(client, plan)
    assert seen.status_code == 404 and seen.json()["detail"] == "Not found"   # as any unknown route


def test_a_provider_with_nothing_linked_reads_nothing(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    plan = agreed_plan(client)
    seen = read(client, plan)
    assert seen.status_code == 404 and seen.json()["detail"] == "No wrap-up for this plan."


def test_a_wrap_up_re_planned_as_a_departure_is_no_longer_the_providers_to_read(client, isolated_app_database,
                                                                                 enabled):
    seed(isolated_app_database)
    plan = agreed_plan(client)
    case_id = open_ending(client, plan).json()["id"]
    stay = client.get(f"/api/horse-stays/{case_id}", headers=h(MANAGER)).json()
    moved = client.post(f"/api/horse-stays/{case_id}/plan", headers=h(MANAGER), json={
        "request_id": "sw-plan-0001", "version": stay["version"], "departure_type": "physical_departure"})
    assert moved.status_code == 200, moved.text
    assert read(client, plan).status_code == 404                  # the link went with the service ending
