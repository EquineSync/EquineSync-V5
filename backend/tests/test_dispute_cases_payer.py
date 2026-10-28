"""FF-27-R010 x FF-27-R008: under PROVIDER_FEATURES=payer_designation the
invoice's current payer raises a dispute about it, and the horse owner reads
the case without acting on it (core/dispute_cases.py). Real application,
normal JWT, test DB; the designation is made through Finance's own route."""
import pytest

from tests.test_dispute_cases import OTHER_OWNER, OWNER, VET, h, open_case, seed, step

DESIGNATIONS = "/api/billing/provider-payer-designations"


@pytest.fixture
def both(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes,payer_designation,credentials")


def designate(client, db):
    db.horses.insert_one({"id": "dc-h1", "barn_id": "dc-barn", "name": "Bella", "owner_id": OWNER})
    for uid in (OWNER, OTHER_OWNER):   # adult billing age confirmed, as Finance's own tests set it
        db.users.update_one({"id": uid}, {"$set": {"minor_status": "adult"}})
    made = client.post(DESIGNATIONS, headers=h(OWNER), json={
        "request_id": "dc-designate-1", "horse_id": "dc-h1", "provider_user_id": VET, "payer_kind": "user",
        "payer_user_id": OTHER_OWNER, "effective_from": "2020-01-01"})
    assert made.status_code == 200, made.text
    row = client.post(f"{DESIGNATIONS}/{made.json()['id']}/accept", headers=h(OTHER_OWNER),
                      json={"version": 1, "accept_responsibility": True})
    assert row.status_code == 200, row.text
    d = row.json()
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {
        "payer_kind": "user", "payer_id": OTHER_OWNER, "payer_name": "Other",
        "payer_designation_id": d["id"], "payer_designation_version": d["version"]}})
    return d


def test_the_designated_payer_raises_it_and_the_owner_reads_it(client, isolated_app_database, both):
    db = seed(isolated_app_database)
    designate(client, db)
    refused = open_case(client, uid=OWNER)
    assert refused.status_code == 403 and "Someone else pays" in refused.json()["detail"]
    made = open_case(client, uid=OTHER_OWNER)
    assert made.status_code == 201, made.text
    cid = made.json()["id"]
    assert made.json()["opened_by"] == OTHER_OWNER and made.json()["invoice_owner_id"] == OWNER
    # The owner reads the case and finds it in their list, but acts on nothing in it.
    assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).status_code == 200
    assert cid in [c["id"] for c in client.get("/api/disputes", headers=h(OWNER)).json()["items"]]
    for path, body in (("evidence", {"note": "I was there"}), ("withdraw", None)):
        assert step(client, OWNER, cid, path, body).status_code == 403, path
    assert step(client, OTHER_OWNER, cid, "evidence", {"note": "Receipt attached"}).status_code == 200


def test_when_the_designation_lapses_the_owner_raises_it_again(client, isolated_app_database, both):
    db = seed(isolated_app_database)
    designate(client, db)
    db.provider_payer_designations.update_many({}, {"$set": {"status": "revoked"}})
    assert open_case(client, uid=OTHER_OWNER).status_code == 404
    assert open_case(client, uid=OWNER).status_code == 201


def test_with_payer_designation_off_the_owner_raises_it_as_before(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes")
    db = seed(isolated_app_database)
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"payer_kind": "user", "payer_id": OTHER_OWNER}})
    assert open_case(client, uid=OTHER_OWNER).status_code == 404
    made = open_case(client, uid=OWNER)
    assert made.status_code == 201 and made.json().get("invoice_owner_id") is None


# Review of 003de1a0, 27 Oct 2026: who acts is decided from who pays now.

def test_after_a_lapse_the_owner_acts_on_the_case_and_the_ex_payer_reads_nothing(client, isolated_app_database,
                                                                                 both):
    db = seed(isolated_app_database)
    designate(client, db)
    cid = open_case(client, uid=OTHER_OWNER).json()["id"]
    db.provider_payer_designations.update_many({}, {"$set": {"status": "revoked"}})
    assert client.get(f"/api/disputes/{cid}", headers=h(OTHER_OWNER)).status_code == 404
    assert cid not in [c["id"] for c in client.get("/api/disputes", headers=h(OTHER_OWNER)).json()["items"]]
    assert step(client, OTHER_OWNER, cid, "withdraw").status_code == 404
    assert step(client, OWNER, cid, "evidence", {"note": "I pay this now"}).status_code == 200
    assert step(client, OWNER, cid, "withdraw").json()["status"] == "withdrawn"
    assert open_case(client, uid=OWNER).status_code == 201        # the lines are free again


def test_the_owner_reads_and_cannot_decide_remedies_or_close(client, isolated_app_database, both):
    db = seed(isolated_app_database)
    designate(client, db)
    cid = open_case(client, uid=OTHER_OWNER, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    rid = client.post(f"/api/disputes/{cid}/remedies", headers=h(VET),
                      json={"kind": "apology", "detail": "Sorry"}).json()["remedies"][0]["id"]
    decide = f"/api/disputes/{cid}/remedies/{rid}/decision"
    assert client.post(decide, headers=h(OWNER), json={"decision": "accept"}).status_code == 403
    assert step(client, OWNER, cid, "close").status_code == 403
    assert client.post(decide, headers=h(OTHER_OWNER), json={"decision": "accept"}).status_code == 200


def test_any_of_a_barn_payers_staff_acts_and_a_colleagues_draft_stays_theirs(client, isolated_app_database, both,
                                                                             monkeypatch):
    from core import provider_payer_designation as ppd
    seed(isolated_app_database)
    staff = {OWNER, OTHER_OWNER}   # both stand in as the barn payer's billing staff here

    async def access(db_, user, invoice):
        if user.get("id") in staff and invoice and invoice.get("id") == "pinv_dc1":
            return {"access": "payer", "can_pay": True, "basis": "designated", "payer_kind": "facility",
                    "payer_id": "dc-barn", "payer_name": "Barn", "basis_ref": "designated:x:1"}
        return None
    monkeypatch.setattr(ppd, "provider_invoice_access", access)

    async def visible(db_, user, extra_query=None):
        return [{"id": "pinv_dc1", "payer_access": {"access": "payer"}}] if user.get("id") in staff else []
    monkeypatch.setattr(ppd, "visible_provider_invoices", visible)
    draft = open_case(client, uid=OWNER, draft=True).json()["id"]
    assert client.get(f"/api/disputes/{draft}", headers=h(OTHER_OWNER)).status_code == 404   # a colleague's draft
    cid = client.post(f"/api/disputes/{draft}/submit", headers=h(OWNER)).json()["id"]
    assert client.get(f"/api/disputes/{cid}", headers=h(OTHER_OWNER)).status_code == 200
    assert step(client, OTHER_OWNER, cid, "evidence", {"note": "Barn ledger attached"}).status_code == 200
    assert cid in [c["id"] for c in client.get("/api/disputes", headers=h(OTHER_OWNER)).json()["items"]]


# Review of 1fea47c6, 27 Oct 2026.

def test_a_lapsed_designee_replaying_the_open_reads_nothing(client, isolated_app_database, both):
    db = seed(isolated_app_database)
    designate(client, db)
    cid = open_case(client, uid=OTHER_OWNER, operation_id="op-1").json()["id"]
    db.provider_payer_designations.update_many({}, {"$set": {"status": "revoked"}})
    step(client, OWNER, cid, "evidence", {"note": "OWNER SECRET NOTE"})
    replay = open_case(client, uid=OTHER_OWNER, operation_id="op-1")
    assert replay.status_code == 404 and "OWNER SECRET NOTE" not in replay.text


def test_a_stranded_draft_complaint_does_not_lock_the_invoice(client, isolated_app_database, both):
    db = seed(isolated_app_database)
    designate(client, db)
    draft = open_case(client, uid=OTHER_OWNER, kind="service_complaint", lines=[], draft=True)
    assert draft.status_code == 201 and draft.json()["complaint_invoice_id"] is None
    db.provider_payer_designations.update_many({}, {"$set": {"status": "revoked"}})
    made = open_case(client, uid=OWNER, kind="service_complaint", lines=[], summary="The owner's own")
    assert made.status_code == 201 and made.json()["complaint_invoice_id"] == "pinv_dc1"


def test_switching_the_designation_off_hands_the_case_to_the_owner(client, isolated_app_database, both,
                                                                   monkeypatch):
    db = seed(isolated_app_database)
    designate(client, db)
    cid = open_case(client, uid=OTHER_OWNER).json()["id"]
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes")
    assert client.get(f"/api/disputes/{cid}", headers=h(OTHER_OWNER)).status_code == 404
    assert step(client, OTHER_OWNER, cid, "evidence", {"note": "x"}).status_code == 404
    assert step(client, OWNER, cid, "evidence", {"note": "I pay again"}).status_code == 200
    assert cid in [c["id"] for c in client.get("/api/disputes", headers=h(OWNER)).json()["items"]]
