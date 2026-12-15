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


def test_a_payers_draft_withdrawn_unsent_is_never_shown_to_the_horse_owner(client, isolated_app_database, both,
                                                                           monkeypatch):
    db = seed(isolated_app_database)
    designate(client, db)
    cid = open_case(client, uid=OTHER_OWNER, draft=True).json()["id"]
    assert step(client, OTHER_OWNER, cid, "withdraw").json()["status"] == "withdrawn"
    assert client.get(f"/api/disputes/{cid}", headers=h(OTHER_OWNER)).status_code == 200    # its author keeps it
    sent = open_case(client, uid=OTHER_OWNER).json()["id"]                  # one that was sent stays the owner's to read
    assert step(client, OTHER_OWNER, sent, "withdraw").status_code == 200
    for features in ("disputes,payer_designation,credentials", "disputes"):   # and once the owner is the payer again
        monkeypatch.setenv("PROVIDER_FEATURES", features)
        assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).status_code == 404, features
        assert [c["id"] for c in client.get("/api/disputes", headers=h(OWNER)).json()["items"]] == [sent], features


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


CO_OWNER = "dc-co-owner"
SHARED = {"id", "kind", "status", "version", "source", "barn_id", "horse_id", "invoice_id", "visit_id",
          "respondent_name", "disputed_amount", "protective_hold", "created_at", "closed_at",
          "lines", "outcome", "treatment", "details_withheld"}


def _only_shared(case):
    """The shared view's exact keys (an allowlist), so a new private field can't pass unnoticed."""
    assert set(case) <= SHARED, sorted(set(case) - SHARED)
    for line in case["lines"]:
        assert set(line) <= {"index", "description", "line_amount", "disputed_amount"}, line
    assert set(case["outcome"] or {}) <= {"state", "resolution", "obligation_treatment", "amount", "at"}
    assert set(case["treatment"] or {}) <= {"state", "kind", "confirmed_at"}


def _co_owner(db, monkeypatch, *, on=True):
    """C98: a second owner named on the horse, who may choose the invoice's payer under co_owner_payers."""
    if on:
        monkeypatch.setenv("FINANCE_FEATURES", "co_owner_payers")
    else:
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    db.users.insert_one({"id": CO_OWNER, "barn_id": "dc-barn", "role": "horse_owner", "full_name": "Co Owner",
                         "email": "co@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "m-co", "user_id": CO_OWNER, "account_id": "dc-barn", "barn_id": "dc-barn",
                                       "account_type": "facility", "role": "horse_owner", "role_status": "active",
                                       "membership_status": "active"})
    db.horses.update_one({"id": "dc-h1"}, {"$set": {"secondary_owner_ids": [CO_OWNER]}})
    from core.auth import create_token
    return {"Authorization": "Bearer " + create_token(CO_OWNER, "horse_owner", "dc-barn"), "X-Active-Barn": "dc-barn"}


def test_a_co_owner_reads_that_a_dispute_exists_without_the_payers_words(client, isolated_app_database, both,
                                                                         monkeypatch):
    db = seed(isolated_app_database)
    designate(client, db)
    co = _co_owner(db, monkeypatch)
    cid = open_case(client, uid=OTHER_OWNER, summary="My bank says I was charged twice").json()["id"]
    assert step(client, OTHER_OWNER, cid, "evidence", {"note": "Statement shows my account number"}).status_code == 200
    seen = client.get(f"/api/disputes/{cid}", headers=co)
    assert seen.status_code == 200, seen.text
    case = seen.json()
    assert case["details_withheld"] is True and case["kind"] == "invoice_dispute" and case["status"]
    assert case["disputed_amount"] == 30 and [line["index"] for line in case["lines"]] == [1]
    _only_shared(case)
    assert "charged twice" not in seen.text and "account number" not in seen.text
    listed = [c for c in client.get("/api/disputes", headers=co).json()["items"] if c["id"] == cid]
    assert len(listed) == 1 and listed[0]["details_withheld"] is True
    _only_shared(listed[0])
    acted = client.post(f"/api/disputes/{cid}/evidence", headers=co, json={"note": "Me too"})
    assert acted.status_code == 403, acted.text   # reads, acts on nothing
    for who in (OWNER, OTHER_OWNER, VET):   # the invoice's owner, the payer who raised it, the provider: the whole case
        full = client.get(f"/api/disputes/{cid}", headers=h(who)).json()
        assert "details_withheld" not in full and full["evidence"][0]["note"] == "Statement shows my account number", who


def test_switch_off_a_co_owner_reads_no_dispute(client, isolated_app_database, both, monkeypatch):
    db = seed(isolated_app_database)
    designate(client, db)
    co = _co_owner(db, monkeypatch, on=False)
    cid = open_case(client, uid=OTHER_OWNER).json()["id"]
    assert client.get(f"/api/disputes/{cid}", headers=co).status_code == 404
    assert cid not in [c["id"] for c in client.get("/api/disputes", headers=co).json()["items"]]


def test_an_owner_who_raised_it_keeps_the_whole_case_after_a_designation(client, isolated_app_database, both,
                                                                         monkeypatch):
    db = seed(isolated_app_database)
    db.horses.insert_one({"id": "dc-h1", "barn_id": "dc-barn", "name": "Bella", "owner_id": OWNER})
    _co_owner(db, monkeypatch)
    cid = open_case(client, uid=OWNER).json()["id"]
    assert step(client, OWNER, cid, "evidence", {"note": "My own note"}).status_code == 200
    db.horses.delete_one({"id": "dc-h1"})   # designate() makes the horse afresh
    designate(client, db)
    db.horses.update_one({"id": "dc-h1"}, {"$set": {"secondary_owner_ids": [CO_OWNER]}})
    mine = client.get(f"/api/disputes/{cid}", headers=h(OWNER))
    assert mine.status_code == 200 and "details_withheld" not in mine.json()
    assert mine.json()["evidence"][0]["note"] == "My own note"


def test_a_co_owner_reads_the_outcome_without_its_explanation(client, isolated_app_database, both, monkeypatch):
    from tests.test_dispute_cases import PARTIAL, to_review
    db = seed(isolated_app_database)
    designate(client, db)
    co = _co_owner(db, monkeypatch)
    cid = open_case(client, uid=OTHER_OWNER).json()["id"]
    to_review(client, cid)
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 200
    outcome = client.get(f"/api/disputes/{cid}", headers=co).json()["outcome"]
    assert outcome["resolution"] == "partial" and outcome["obligation_treatment"] == "refund" and outcome["amount"] == 15
    assert "summary" not in outcome and "by" not in outcome   # the explanation can quote the payer's evidence
    assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).json()["outcome"]["summary"] == PARTIAL["summary"]


def test_a_co_owner_reads_a_rejected_correction_without_its_notes_or_ids(client, isolated_app_database, both,
                                                                       monkeypatch):
    from tests.test_dispute_cases import PARTIAL, to_review
    db = seed(isolated_app_database)
    designate(client, db)
    co = _co_owner(db, monkeypatch)
    cid = open_case(client, uid=OTHER_OWNER).json()["id"]
    to_review(client, cid)
    assert step(client, VET, cid, "outcome", dict(PARTIAL, obligation_treatment="credit")).status_code == 200
    assert step(client, OTHER_OWNER, cid, "outcome/accept").status_code == 200
    assert step(client, VET, cid, "correction", {"note": "Credit noted against your card ending 4242"}).status_code == 200
    rejected = step(client, OTHER_OWNER, cid, "correction/reject", {"text": "My bank statement shows nothing"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["treatment"]["history"][0]["reason"] == "My bank statement shows nothing"
    seen = client.get(f"/api/disputes/{cid}", headers=co)
    assert seen.status_code == 200 and seen.json()["treatment"] == {"state": "awaiting_correction", "kind": "credit"}
    _only_shared(seen.json())
    listed = client.get("/api/disputes", headers=co)
    for text in (seen.text, listed.text):
        for private in ("bank statement", "ending 4242", OTHER_OWNER, VET):
            assert private not in text, private
