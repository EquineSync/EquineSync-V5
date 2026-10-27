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
    assert refused.status_code == 403 and "Another adult pays" in refused.json()["detail"]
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
