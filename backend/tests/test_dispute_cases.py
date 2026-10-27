"""FF-27-R008 dispute cases on provider invoices (core/dispute_cases.py;
founder adoption 27 Oct 2026 of BPF-FD-016, BPF-WF-009, BPF-SM-008) behind
PROVIDER_FEATURES=disputes. Real application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN, VET_BARN = "dc-barn", "dc-vet-home"
OWNER, VET, OTHER_OWNER, OTHER_VET, KID = "dc-owner", "dc-vet", "dc-other-owner", "dc-other-vet", "dc-kid"
ROLES = {OWNER: ("horse_owner", BARN), VET: ("veterinarian", VET_BARN), OTHER_OWNER: ("horse_owner", BARN),
         OTHER_VET: ("veterinarian", VET_BARN), KID: ("horse_owner", BARN)}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes")


def h(uid):
    role, barn = ROLES[uid]
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Dispute Barn", "status": "active"},
                          {"id": VET_BARN, "name": "Vet Practice", "status": "active"}])
    for uid, (role, barn) in ROLES.items():
        extra = {"minor_status": "minor_13_to_17"} if uid == KID else {}
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    for inv, owner in (("pinv_dc1", OWNER), ("pinv_kid", KID)):
        db.provider_invoices.insert_one({
            "id": inv, "barn_id": BARN, "provider_user_id": VET, "provider_name": "Dr Vet", "horse_id": "dc-h1",
            "owner_id": owner, "status": "open", "total": 150.0, "created_at": "2030-01-01T00:00:00+00:00",
            "items": [{"description": "Exam", "amount": 100.0}, {"description": "Vaccine", "amount": 50.0}]})
    return db


def open_case(client, uid=OWNER, **over):
    body = {"kind": "invoice_dispute", "invoice_id": "pinv_dc1", "summary": "The vaccine was not given",
            "lines": [{"index": 1, "amount": 30}]}
    body.update(over)
    return client.post("/api/disputes", headers=h(uid), json=body)


def step(client, uid, cid, path, json=None):
    return client.post(f"/api/disputes/{cid}/{path}", headers=h(uid), json=json)


def to_review(client, cid):
    assert step(client, VET, cid, "acknowledge").status_code == 200
    assert step(client, VET, cid, "review").status_code == 200
    assert step(client, VET, cid, "response", {"text": "The vaccine was given on the day"}).status_code == 200


PARTIAL = {"resolution": "partial", "obligation_treatment": "refund", "summary": "Refund half the vaccine line",
           "links": [{"type": "refund_receipt", "id": "re_test_123"}]}


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.post("/api/disputes", headers=h(OWNER), json={"x": 1}).status_code == 404
    assert client.get("/api/disputes", headers=h(OWNER)).status_code == 404
    for path in ("submit", "acknowledge", "review", "withdraw", "outcome/accept"):
        assert step(client, OWNER, "dsp_x", path).status_code == 404, path


def test_the_workflow_runs_intake_to_close_and_keeps_every_step(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    before = db.provider_invoices.find_one({"id": "pinv_dc1"}, {"_id": 0})
    r = open_case(client)
    assert r.status_code == 201, r.text
    case = r.json()
    cid = case["id"]
    assert case["status"] == "submitted" and case["protective_hold"] is True and case["disputed_amount"] == 30.0
    assert case["lines"] == [{"index": 1, "description": "Vaccine", "line_amount": 50.0, "disputed_amount": 30.0}]
    assert {"type": "invoice", "id": "pinv_dc1"} in case["links"]
    assert step(client, VET, cid, "acknowledge").json()["status"] == "received"
    assert step(client, VET, cid, "review").json()["status"] == "under_review"
    asked = step(client, VET, cid, "request-information", {"text": "Which day was the visit?"}).json()
    assert asked["status"] == "awaiting_information"
    answered = step(client, OWNER, cid, "information", {"text": "3 March"}).json()
    assert answered["status"] == "under_review" and answered["information_requests"][0]["answer"] == "3 March"
    evidence = {"note": "Visit log attached", "links": [{"type": "provider_visit", "id": "pvis_1"}]}
    assert step(client, VET, cid, "evidence", evidence).status_code == 200
    assert step(client, VET, cid, "response", {"text": "Only one dose was given"}).status_code == 200
    proposed = step(client, VET, cid, "outcome", PARTIAL).json()
    assert proposed["outcome"]["state"] == "proposed" and proposed["status"] == "under_review"
    closed = step(client, OWNER, cid, "outcome/accept").json()
    assert closed["status"] == "partially_resolved" and closed["closed_at"] and closed["protective_hold"] is False
    assert closed["outcome"]["obligation_treatment"] == "refund"
    assert {"type": "refund_receipt", "id": "re_test_123"} in closed["links"]
    assert {"type": "provider_visit", "id": "pvis_1"} in closed["links"]
    assert [e["step"] for e in closed["events"]] == [
        "intake", "classify", "protective_hold", "received", "review", "information_requested",
        "information_provided", "evidence", "response", "outcome_proposed", "close"]
    # The case never changes the invoice: corrections go through the provider's own refund/void flow.
    assert db.provider_invoices.find_one({"id": "pinv_dc1"}, {"_id": 0}) == before
    assert db.audit_log.count_documents({"action": {"$regex": "^dispute_case\\."}}) == 9   # one per request


def test_the_disputed_amount_is_held_apart_only_while_the_case_is_open(client, isolated_app_database, enabled):
    import asyncio
    import os

    from motor.motor_asyncio import AsyncIOMotorClient

    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    cid = open_case(client, lines=[{"index": 0}, {"index": 1, "amount": 20}]).json()["id"]

    async def held():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await dc.disputed_amounts(motor[db.name], "pinv_dc1")
        finally:
            motor.close()
    assert asyncio.run(held()) == {0: 100.0, 1: 20.0}          # undisputed 30.00 of the vaccine line stays owed
    step(client, OWNER, cid, "withdraw")
    assert asyncio.run(held()) == {}


def test_a_chargeback_is_not_opened_here(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = open_case(client, kind="chargeback")
    assert r.status_code == 422 and "card network" in r.json()["detail"]
    assert db.dispute_cases.count_documents({}) == 0


@pytest.mark.parametrize("kind", ["service_complaint", "contractual_dispute", "payment_dispute",
                                  "unauthorized_payment_report"])
def test_every_other_kind_is_kept_distinct(client, isolated_app_database, enabled, kind):
    seed(isolated_app_database)
    r = open_case(client, kind=kind, lines=[])
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == kind and r.json()["protective_hold"] is False


@pytest.mark.parametrize("over,status", [
    ({"kind": "complaint"}, 422),
    ({"lines": []}, 422),                                   # an invoice dispute names its lines
    ({"lines": [{"index": 5}]}, 422),
    ({"lines": [{"index": 1}, {"index": 1}]}, 422),
    ({"lines": [{"index": 1, "amount": 60}]}, 422),         # more than the line
    ({"lines": [{"index": 1, "amount": 0}]}, 422),
    ({"lines": [{"index": True}]}, 422),
    ({"links": [{"type": "bank", "id": "x"}]}, 422),
    ({"summary": "   "}, 422),
    ({"invoice_id": "pinv_nope"}, 404),
])
def test_what_opening_refuses(client, isolated_app_database, enabled, over, status):
    db = seed(isolated_app_database)
    assert open_case(client, **over).status_code == status
    assert db.dispute_cases.count_documents({}) == 0


def test_only_the_invoices_payer_opens_and_only_the_parties_see(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert open_case(client, uid=OTHER_OWNER).status_code == 404
    assert open_case(client, uid=KID, invoice_id="pinv_kid").status_code == 403    # a guardian raises it (not built)
    cid = open_case(client).json()["id"]
    for uid in (OTHER_OWNER, OTHER_VET):
        assert client.get(f"/api/disputes/{cid}", headers=h(uid)).status_code == 404
        assert client.get("/api/disputes", headers=h(uid)).json()["items"] == []
    assert [c["id"] for c in client.get("/api/disputes", headers=h(VET)).json()["items"]] == [cid]
    assert db.dispute_cases.count_documents({}) == 1


def test_neither_side_settles_alone(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    assert step(client, OWNER, cid, "acknowledge").status_code == 403
    to_review(client, cid)
    assert step(client, OWNER, cid, "outcome", PARTIAL).status_code == 403     # the payer does not propose
    assert step(client, VET, cid, "outcome/accept").status_code == 403         # the provider does not accept
    assert step(client, OWNER, cid, "outcome/accept").status_code == 409       # nothing proposed yet
    assert step(client, VET, cid, "withdraw").status_code == 403


def test_an_outcome_needs_a_response_and_a_consistent_treatment(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    step(client, VET, cid, "review")
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 409       # no response yet
    step(client, VET, cid, "response", {"text": "Looking into it"})
    bad = dict(PARTIAL, obligation_treatment="no_change")
    assert step(client, VET, cid, "outcome", bad).status_code == 422
    assert step(client, VET, cid, "outcome", dict(PARTIAL, resolution="maybe")).status_code == 422
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 200
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 409       # one proposal waits at a time


def test_an_appeal_keeps_the_earlier_proposal_and_reopens_review(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    step(client, VET, cid, "outcome", PARTIAL)
    appealed = step(client, OWNER, cid, "outcome/appeal", {"text": "The whole line should be refunded"}).json()
    assert appealed["status"] == "under_review" and appealed["outcome"]["state"] == "appealed"
    assert appealed["outcome"]["history"][0]["resolution"] == "partial"
    assert step(client, OWNER, cid, "outcome/accept").status_code == 409
    full = {"resolution": "full", "obligation_treatment": "refund", "summary": "Refund the vaccine line"}
    assert step(client, VET, cid, "outcome", full).status_code == 200
    closed = step(client, OWNER, cid, "outcome/accept").json()
    assert closed["status"] == "resolved" and closed["outcome"]["history"][0]["appeal"].startswith("The whole")


def test_a_draft_is_the_payers_own_until_submitted(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    case = open_case(client, draft=True).json()
    assert case["status"] == "draft" and case["protective_hold"] is False
    assert client.get(f"/api/disputes/{case['id']}", headers=h(VET)).status_code == 404
    assert client.get("/api/disputes", headers=h(VET)).json()["items"] == []
    submitted = step(client, OWNER, case["id"], "submit").json()
    assert submitted["status"] == "submitted" and submitted["protective_hold"] is True
    assert [e["step"] for e in submitted["events"]] == ["intake", "classify", "protective_hold"]
    assert step(client, OWNER, case["id"], "submit").status_code == 409


def test_a_withdrawn_case_is_closed_to_every_step(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    out = step(client, OWNER, cid, "withdraw").json()
    assert out["status"] == "withdrawn" and out["closed_at"] and out["protective_hold"] is False
    assert step(client, VET, cid, "acknowledge").status_code == 409
    assert step(client, VET, cid, "evidence", {"note": "late"}).status_code == 409
    assert step(client, OWNER, cid, "withdraw").status_code == 409


def test_a_party_who_is_no_longer_current_or_no_longer_a_provider_cannot_act(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    db.users.update_one({"id": VET}, {"$set": {"role": "horse_owner"}})
    r = client.post(f"/api/disputes/{cid}/acknowledge",
                    headers={"Authorization": "Bearer " + create_token(VET, "horse_owner", VET_BARN),
                             "X-Active-Barn": VET_BARN})
    assert r.status_code == 403
    for state in ({"role_status": "pending_review"}, {"role_status": "rejected"}):
        db.users.update_one({"id": VET}, {"$set": {"role": "veterinarian", **state}})
        assert step(client, VET, cid, "acknowledge").status_code == 403    # refused at sign-in


def test_a_step_on_a_stale_version_is_refused(client, isolated_app_database, enabled, monkeypatch):
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    real_get = dc.get

    async def stale_get(dbx, user, case_id):
        row = await real_get(dbx, user, case_id)
        db.dispute_cases.update_one({"id": case_id}, {"$inc": {"version": 1}})   # someone else moved it
        return row
    monkeypatch.setattr(dc, "get", stale_get)
    r = step(client, VET, cid, "acknowledge")
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert db.dispute_cases.find_one({"id": cid})["status"] == "submitted"
