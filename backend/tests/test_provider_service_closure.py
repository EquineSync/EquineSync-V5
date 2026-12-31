"""FF-46-R008: service versus financial closure (core/provider_service_closure.py), behind
PROVIDER_FEATURES=service_closure. Founder adoption 27 Oct 2026, answer 31 Oct 2026. Real application,
normal JWT, test DB."""
import asyncio
import os

import pytest

from core.auth import create_token

BARN = "sc-barn"
OWNER, VET, OTHER_VET, STRANGER, KID, GUARD = "sc-owner", "sc-vet", "sc-vet2", "sc-stranger", "sc-kid", "sc-guard"
ROLES = {OWNER: "horse_owner", VET: "veterinarian", OTHER_VET: "veterinarian", STRANGER: "horse_owner",
         KID: "horse_owner", GUARD: "parent"}
VISIT = "pvisit_sc1"


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_closure,provider_visits,disputes")


def result(horse_id, outcome="completed", version=1):
    return {"horse_id": horse_id, "version": version, "corrects_version": None, "outcome": outcome,
            "service_performed": "Spring vaccines", "notes": "All fine", "remaining_work": None,
            "follow_up_due": None, "performed_on": "2026-10-20", "recorded_at": "2026-10-20T15:00:00+00:00",
            "recorded_by": VET, "operation_id": None}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "s_sc"} if uid == KID else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "s_sc", "barn_id": BARN, "minor_status": "minor_13_to_17", "user_id": KID})
    db.guardian_links.insert_one({"id": "gl_sc", "barn_id": BARN, "guardian_user_id": GUARD,
                                  "student_profile_id": "s_sc", "status": "active",
                                  "authority_scopes": ["COMMUNICATION"], "version": 1})
    db.horses.insert_many([{"id": "sc-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER},
                           {"id": "sc-h2", "barn_id": BARN, "name": "Pip", "owner_id": KID}])
    for hid in ("sc-h1", "sc-h2"):
        db.horse_provider_assignments.insert_one({"id": f"a-{hid}", "horse_id": hid, "barn_id": BARN,
                                                  "provider_user_id": VET, "status": "active", "category": "vet"})
    db.provider_visits.insert_one({
        "id": VISIT, "operation_id": None, "provider_user_id": VET, "provider_name": "Sc-Vet", "barn_id": BARN,
        "horse_ids": ["sc-h1", "sc-h2"], "category": "vet", "service": "Vaccines",
        "timing": {"mode": "day", "day": "2026-10-20"}, "timing_history": [], "status": "planned",
        "results": [result("sc-h1"), result("sc-h2", "deferred")], "created_at": "2026-10-10T00:00:00+00:00",
        "updated_at": "2026-10-20T15:00:00+00:00", "revision": 2})
    db.provider_invoices.insert_one({"id": "pinv_sc1", "provider_user_id": VET, "horse_id": "sc-h1",
                                     "owner_id": OWNER, "provider_visit_id": VISIT, "status": "open", "total": 120.0,
                                     "due_date": "2026-10-01", "created_at": "2026-10-20T16:00:00+00:00"})
    return db


def closure(client, uid, horse="sc-h1"):
    return client.get(f"/api/horses/{horse}/provider-visits/{VISIT}/closure", headers=h(uid))


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,disputes")
    seed(isolated_app_database)
    assert closure(client, OWNER).status_code == 404
    assert client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/question", headers=h(OWNER),
                       json={"text": "Hi"}).status_code == 404
    assert client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER),
                       json={"summary": "x"}).status_code == 404


def test_service_and_money_are_shown_apart_and_neither_moves_the_other(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    out = closure(client, OWNER)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["service"] == {**body["service"], "state": "completed", "closed": True}
    assert body["money"]["state"] == "open"                      # an overdue invoice does not reopen the service
    assert [i["id"] for i in body["money"]["invoices"]] == ["pinv_sc1"]
    assert body["acting_for"] is None
    db.provider_invoices.update_one({"id": "pinv_sc1"}, {"$set": {"status": "paid"}})
    assert closure(client, OWNER).json()["money"]["state"] == "settled"
    db.provider_invoices.delete_many({})
    after = closure(client, OWNER).json()
    assert after["money"] == {"state": "not_invoiced", "invoices": []} and after["service"]["closed"]


def test_nothing_is_withheld_for_an_unpaid_balance(client, isolated_app_database, on):
    seed(isolated_app_database)
    visits = client.get("/api/horses/sc-h1/provider-visits", headers=h(OWNER))
    assert visits.status_code == 200, visits.text
    mine = next(v for v in visits.json()["items"] if v["id"] == VISIT) if isinstance(visits.json(), dict) \
        else next(v for v in visits.json() if v["id"] == VISIT)
    assert mine["state"] == "completed"
    shown = closure(client, OWNER).json()["service"]["visit"]
    assert shown["state"] == "completed" and "sc-h2" not in str(shown)    # never another horse's part


def test_only_a_decider_reads_the_closure(client, isolated_app_database, on):
    seed(isolated_app_database)
    for uid in (STRANGER, VET, OTHER_VET, KID):
        assert closure(client, uid).status_code == 404
    assert closure(client, OWNER, horse="sc-h2").status_code == 404          # not their horse
    guardian = closure(client, GUARD, horse="sc-h2")
    assert guardian.status_code == 200 and guardian.json()["acting_for"] == KID
    assert guardian.json()["service"]["closed"] is False                   # Pip was deferred


def test_the_owner_and_a_guardian_can_ask_the_provider_a_question(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    out = client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/question", headers=h(OWNER),
                      json={"text": "Was the booster included?"})
    assert out.status_code == 200, out.text
    msg = db.messages.find_one({"id": out.json()["message_id"]})
    assert msg["to_user_id"] == VET and msg["from_user_id"] == OWNER and msg["provider_visit_id"] == VISIT
    assert msg["horse_id"] == "sc-h1" and msg["body"] == "Was the booster included?"
    assert not msg.get("provider_message")          # not a provider-sent message (their sent review)
    g = client.post(f"/api/horses/sc-h2/provider-visits/{VISIT}/question", headers=h(GUARD),
                    json={"text": "When will Pip be seen?"})
    assert g.status_code == 200, g.text
    for uid, horse in ((STRANGER, "sc-h1"), (KID, "sc-h2"), (OWNER, "sc-h2")):
        assert client.post(f"/api/horses/{horse}/provider-visits/{VISIT}/question", headers=h(uid),
                           json={"text": "?"}).status_code == 404
    assert db.audit_log.count_documents({"action": "provider_visit.question_asked"}) == 2


def test_the_owner_raises_a_concern_on_the_dispute_intake_linked_to_the_visit(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    out = client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER),
                      json={"summary": "The record says two vaccines; only one was given."})
    assert out.status_code in (200, 201), out.text
    case = db.dispute_cases.find_one({"visit_id": VISIT})
    assert case["kind"] == "service_complaint" and case["horse_id"] == "sc-h1"
    assert case["respondent_user_id"] == VET
    assert any(l["type"] == "provider_visit" and l["id"] == VISIT for l in case["links"])
    assert [c["id"] for c in closure(client, OWNER).json()["concerns"]] == [case["id"]]
    assert client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(STRANGER),
                       json={"summary": "x"}).status_code == 404


def test_a_concern_waits_for_the_dispute_intake(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_closure,provider_visits")
    seed(isolated_app_database)
    assert client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER),
                       json={"summary": "x"}).status_code == 409


def test_an_invoice_names_only_the_providers_own_live_visit_with_that_horse(client, isolated_app_database, on):
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_service_closure as sc
    db = seed(isolated_app_database)
    db.provider_visits.insert_one({"id": "pvisit_cancelled", "provider_user_id": VET, "horse_ids": ["sc-h1"],
                                   "status": "cancelled", "results": []})

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        mdb = motor[db.name]
        out = {}
        try:
            out["own"] = await sc.link_for_invoice(mdb, {"id": VET}, visit_id=VISIT, horse_id="sc-h1")
            for name, provider, visit, horse in (("other", OTHER_VET, VISIT, "sc-h1"),
                                                 ("cancelled", VET, "pvisit_cancelled", "sc-h1"),
                                                 ("horse", VET, VISIT, "sc-h3"),
                                                 ("missing", VET, "pvisit_nope", "sc-h1")):
                try:
                    await sc.link_for_invoice(mdb, {"id": provider}, visit_id=visit, horse_id=horse)
                    out[name] = 200
                except HTTPException as exc:
                    out[name] = exc.status_code
        finally:
            motor.close()
        return out
    assert asyncio.run(go()) == {"own": VISIT, "other": 404, "cancelled": 409, "horse": 422, "missing": 404}


def test_an_invoice_cannot_name_a_visit_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    seed(isolated_app_database)
    out = client.post("/api/service-provider/invoices", headers=h(VET),
                      json={"horse_id": "sc-h1", "items": [{"description": "Visit", "quantity": 1, "unit_price": 10}],
                            "visit_id": VISIT})
    assert out.status_code == 422, out.text


@pytest.mark.parametrize("features,says", [("service_closure,provider_visits,disputes", True),
                                           ("provider_visits", False)], ids=["on", "off"])
def test_the_center_says_whether_an_invoice_can_name_a_visit(client, isolated_app_database, monkeypatch,
                                                             features, says):
    # The invoice form offers its visit choice only when this is true, which is when the invoice route takes a visit_id.
    monkeypatch.setenv("PROVIDER_FEATURES", features)
    seed(isolated_app_database)
    center = client.get("/api/service-provider/operating-center", headers=h(VET))
    assert center.status_code == 200, center.text
    assert center.json()["invoice_visits"] is says


def test_a_guardian_without_communication_authority_is_held_by_the_send_path(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.guardian_links.update_one({"id": "gl_sc"}, {"$set": {"authority_scopes": []}})
    out = client.post(f"/api/horses/sc-h2/provider-visits/{VISIT}/question", headers=h(GUARD),
                      json={"text": "When will Pip be seen?"})
    # A link with no authority no longer makes them a decider (lead, 1 Nov 2026), so the horse is not theirs to see.
    assert out.status_code == 404
    assert db.messages.count_documents({"provider_visit_id": VISIT}) == 0


@pytest.mark.parametrize("statuses,expected", [
    (["open"], "open"), (["overdue"], "open"), (["paid"], "settled"), (["refunded"], "settled"),
    (["void"], "not_invoiced"), (["void", "paid"], "settled"), (["paid", "open"], "open")])
def test_the_money_state_follows_the_invoices(client, isolated_app_database, on, statuses, expected):
    db = seed(isolated_app_database)
    db.provider_invoices.delete_many({})
    for n, st in enumerate(statuses):
        db.provider_invoices.insert_one({"id": f"pinv_m{n}", "provider_user_id": VET, "horse_id": "sc-h1",
                                         "owner_id": OWNER, "provider_visit_id": VISIT, "status": st, "total": 50.0,
                                         "created_at": f"2026-10-2{n}T00:00:00+00:00"})
    assert closure(client, OWNER).json()["money"]["state"] == expected


def test_a_bank_payment_on_its_way_reads_processing(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.provider_invoices.update_one({"id": "pinv_sc1"}, {"$set": {"settlement_status": "processing"}})
    assert closure(client, OWNER).json()["money"]["state"] == "processing"


def test_a_later_owner_sees_no_earlier_owners_bills_or_concerns(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.dispute_cases.insert_one({"id": "dc_old", "kind": "service_complaint", "visit_id": VISIT, "horse_id": "sc-h1",
                                 "opened_by": "sc-old-owner", "status": "submitted", "created_at": "2026-10-21"})
    db.provider_invoices.update_one({"id": "pinv_sc1"}, {"$set": {"owner_id": "sc-old-owner"}})
    body = closure(client, OWNER).json()
    assert body["money"] == {"state": "not_invoiced", "invoices": []} and body["concerns"] == []


def test_an_invoice_created_with_the_switch_on_names_the_visit(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    out = client.post("/api/service-provider/invoices", headers=h(VET),
                      json={"horse_id": "sc-h1", "visit_id": VISIT,
                            "items": [{"description": "Vaccines", "quantity": 1, "unit_amount": 80.0, "amount": 80.0}]})
    assert out.status_code == 200, out.text
    inv = db.provider_invoices.find_one({"id": out.json()["id"]})
    assert inv["provider_visit_id"] == VISIT
    assert out.json()["id"] in [i["id"] for i in closure(client, OWNER).json()["money"]["invoices"]]


def test_a_concern_replays_and_a_guardian_or_minor_is_told_to_ask_instead(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    body = {"summary": "Two vaccines recorded, one given.", "operation_id": "sc-op-1"}
    first = client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER), json=body)
    again = client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER), json=body)
    assert first.status_code in (200, 201) and again.json()["id"] == first.json()["id"]
    assert db.dispute_cases.count_documents({"visit_id": VISIT}) == 1
    assert client.post(f"/api/horses/sc-h2/provider-visits/{VISIT}/concern", headers=h(GUARD),
                       json={"summary": "x"}).status_code == 409
    assert client.post(f"/api/horses/sc-h2/provider-visits/{VISIT}/concern", headers=h(KID),
                       json={"summary": "x"}).status_code == 404


def test_an_owner_named_through_an_owner_record_is_told_to_ask_instead(client, isolated_app_database, on):
    db = seed(isolated_app_database)
    db.owners.insert_one({"id": "own-sc", "barn_id": BARN, "user_id": OWNER})
    db.horses.update_one({"id": "sc-h1"}, {"$set": {"owner_id": "own-sc"}})
    assert closure(client, OWNER).status_code == 200
    assert client.post(f"/api/horses/sc-h1/provider-visits/{VISIT}/concern", headers=h(OWNER),
                       json={"summary": "x"}).status_code == 409
