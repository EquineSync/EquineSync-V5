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
            "owner_id": owner, "status": "paid", "total": 150.0, "created_at": "2030-01-01T00:00:00+00:00",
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
           "amount": 15}


def refund_action(db, invoice_id="pinv_dc1", action="refund", aid="pba_dc1", cents=1500, when=None):
    from datetime import datetime, timezone
    db.provider_billing_actions.insert_one({"id": aid, "action": action, "tier": "provider", "invoice_id": invoice_id,
                                            "performed_by": VET, "amount_cents": cents,
                                            "created_at": when or datetime.now(timezone.utc).isoformat()})
    return {"type": "billing_action", "id": aid}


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
    assert {"type": "invoice", "id": "pinv_dc1", "verified": True, "asserted_by": None} in case["links"]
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
    accepted = step(client, OWNER, cid, "outcome/accept").json()
    # Accepting a refund does not close the case: the refund has to exist first, and the hold stays on.
    assert accepted["status"] == "under_review" and accepted["closed_at"] is None and accepted["protective_hold"]
    assert accepted["treatment"] == {"state": "awaiting_correction", "kind": "refund"}
    closed = step(client, VET, cid, "correction", {"links": [refund_action(db)]}).json()
    assert closed["status"] == "partially_resolved" and closed["closed_at"] and closed["protective_hold"] is False
    assert closed["treatment"]["state"] == "verified"
    assert {"type": "billing_action", "id": "pba_dc1", "verified": True, "asserted_by": None} in closed["links"]
    assert {"type": "provider_visit", "id": "pvis_1", "verified": False, "asserted_by": VET} in closed["links"]
    assert [e["step"] for e in closed["events"]] == [
        "intake", "classify", "protective_hold", "received", "review", "information_requested",
        "information_provided", "evidence", "response", "outcome_proposed", "outcome_accepted",
        "obligation_treatment", "correction", "close"]
    # The case never changes the invoice: corrections go through the provider's own refund/void flow.
    assert db.provider_invoices.find_one({"id": "pinv_dc1"}, {"_id": 0}) == before
    assert db.audit_log.count_documents({"action": {"$regex": "^dispute_case\\."}}) == 10   # one per request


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
    ({"links": [{"type": "invoice", "id": "pinv_kid"}]}, 422),   # one invoice per case, linked by the server
    ({"lines": [{"index": 1, "amount": True}]}, 422),
    ({"summary": "   "}, 422),
    ({"invoice_id": "pinv_nope"}, 404),
])
def test_what_opening_refuses(client, isolated_app_database, enabled, over, status):
    db = seed(isolated_app_database)
    assert open_case(client, **over).status_code == status
    assert db.dispute_cases.count_documents({}) == 0


_UNDER_18 = "A dispute can't be raised from an account for someone under 18. Ask your guardian or the barn."


_AGE_UNKNOWN = "A dispute can't be raised here, because we can't confirm your age. Ask the barn."


@pytest.mark.parametrize("status,profile,words", [
    ("minor_13_to_17", None, _UNDER_18),
    ("under_13", None, _UNDER_18),
    # An unknown age is held as protective, and the person may be an adult: they aren't told they're under 18.
    ("unknown", None, _AGE_UNKNOWN),
    # The account says "unknown" but the barn's profile says 13 to 17: they are recorded as a minor, and told so.
    ("unknown", "minor_13_to_17", _UNDER_18),
])
def test_someone_whose_dispute_is_not_taken_is_told_why_in_words_true_of_today(client, isolated_app_database, enabled,
                                                                                status, profile, words):
    db = seed(isolated_app_database)
    db.users.update_one({"id": KID}, {"$set": {"minor_status": status}})
    if profile:
        db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "linked_user_id": KID, "status": "active",
                                        "display_name": "Kid", "minor_status": profile})
    r = open_case(client, uid=KID, invoice_id="pinv_kid")
    assert (r.status_code, r.json()["detail"]) == (403, words)
    assert db.dispute_cases.count_documents({}) == 0


def test_only_the_invoices_payer_opens_and_only_the_parties_see(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert open_case(client, uid=OTHER_OWNER).status_code == 404
    assert open_case(client, uid=KID, invoice_id="pinv_kid").status_code == 403    # not from a minor's own account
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
    assert appealed["status"] == "under_review" and appealed["outcome"] is None
    assert appealed["outcome_history"][0]["resolution"] == "partial"
    assert appealed["outcome_history"][0]["appeal"].startswith("The whole")
    assert step(client, OWNER, cid, "outcome/accept").status_code == 409
    full = {"resolution": "full", "obligation_treatment": "no_change", "summary": "x"}
    assert step(client, VET, cid, "outcome", full).status_code == 422
    full = {"resolution": "no_change", "obligation_treatment": "no_change", "summary": "The dose was given"}
    assert step(client, VET, cid, "outcome", full).status_code == 200
    closed = step(client, OWNER, cid, "outcome/accept").json()
    assert closed["status"] == "resolved" and closed["closed_at"] and closed["protective_hold"] is False
    assert closed["events"][-1]["resolution"] == "no_change"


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


def test_a_draft_withdrawn_before_it_was_sent_is_never_shown_to_the_provider(client, isolated_app_database, enabled):
    visit_seed(seed(isolated_app_database))
    mine = []
    for case in (open_case(client, draft=True), complaint(client, draft=True)):
        assert case.status_code == 201, case.text
        cid = case.json()["id"]
        assert step(client, OWNER, cid, "withdraw").json()["status"] == "withdrawn"
        assert client.get(f"/api/disputes/{cid}", headers=h(VET)).status_code == 404
        assert step(client, VET, cid, "evidence", {"note": "x"}).status_code == 404
        assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).status_code == 200      # its author keeps it
        mine.append(cid)
    assert client.get("/api/disputes", headers=h(VET)).json()["items"] == []
    assert sorted(c["id"] for c in client.get("/api/disputes", headers=h(OWNER)).json()["items"]) == sorted(mine)
    # One that was sent before it was withdrawn stays in the provider's list, whether it began as a draft or not.
    sent = [complaint(client).json()["id"], complaint(client, draft=True).json()["id"]]
    assert step(client, OWNER, sent[1], "submit").status_code == 200
    for cid in sent:
        assert step(client, OWNER, cid, "withdraw").status_code == 200
    assert sorted(c["id"] for c in client.get("/api/disputes", headers=h(VET)).json()["items"]) == sorted(sent)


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


def test_responses_are_appended_and_frozen_while_the_payer_decides(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    assert step(client, VET, cid, "response", {"text": "Correction: one dose only"}).status_code == 200
    step(client, VET, cid, "outcome", PARTIAL)
    assert step(client, VET, cid, "response", {"text": "Changed my mind"}).status_code == 409
    assert step(client, VET, cid, "request-information", {"text": "?"}).status_code == 409
    row = client.get(f"/api/disputes/{cid}", headers=h(OWNER)).json()
    assert [r["text"] for r in row["responses"]] == ["The vaccine was given on the day", "Correction: one dose only"]


def test_a_held_line_is_not_disputed_twice_and_a_retry_returns_the_same_case(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    first = open_case(client, operation_id="op-1").json()
    assert open_case(client, operation_id="op-1").json()["id"] == first["id"]
    assert open_case(client).status_code == 409                                   # line 1 is held already
    assert open_case(client, lines=[{"index": 0}]).status_code == 201             # line 0 is not
    draft = open_case(client, draft=True, lines=[{"index": 0, "amount": 5}]).json()
    assert step(client, OWNER, draft["id"], "submit").status_code == 409          # held by now
    step(client, OWNER, first["id"], "withdraw")
    assert open_case(client).status_code == 201                                   # released, so it can be raised again
    assert db.dispute_cases.count_documents({"protective_hold": True}) == 2


def test_a_refund_correction_must_be_the_refund_on_this_invoice(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    step(client, VET, cid, "outcome", PARTIAL)
    step(client, OWNER, cid, "outcome/accept")
    other = refund_action(db, invoice_id="pinv_kid", aid="pba_other")
    void = refund_action(db, action="void", aid="pba_void")
    for links in ([], [other], [void], [{"type": "refund_receipt", "id": "re_made_up"}]):
        assert step(client, VET, cid, "correction", {"links": links, "note": "done"}).status_code == 422
    assert step(client, OWNER, cid, "correction/confirm").status_code == 409     # nothing to confirm
    assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).json()["protective_hold"] is True


def test_a_credit_correction_closes_when_the_payer_confirms_it(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    assert step(client, VET, cid, "correction", {"note": "too early"}).status_code == 409   # nothing accepted yet
    step(client, VET, cid, "outcome", dict(PARTIAL, obligation_treatment="credit"))
    step(client, OWNER, cid, "outcome/accept")
    assert step(client, VET, cid, "correction", {}).status_code == 422             # say what was done
    waiting = step(client, VET, cid, "correction", {"note": "Credit of $25 on the next invoice"}).json()
    assert waiting["treatment"]["state"] == "awaiting_confirmation" and waiting["closed_at"] is None
    assert step(client, VET, cid, "correction/confirm").status_code == 403         # only the payer confirms
    closed = step(client, OWNER, cid, "correction/confirm").json()
    assert closed["status"] == "partially_resolved" and closed["treatment"]["state"] == "confirmed"
    for path in ("outcome/accept", "withdraw", "correction/confirm"):
        assert step(client, OWNER, cid, path).status_code == 409, path


def test_third_parties_and_wrong_sides_cannot_take_any_step(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    draft = open_case(client, draft=True).json()["id"]
    assert step(client, VET, draft, "submit").status_code == 404                  # the provider cannot see a draft
    cid = open_case(client, lines=[{"index": 0}]).json()["id"]
    for uid in (OTHER_OWNER, OTHER_VET):
        for path, body in (("acknowledge", None), ("evidence", {"note": "x"}), ("withdraw", None),
                           ("information", {"text": "x"}), ("response", {"text": "x"})):
            assert step(client, uid, cid, path, body).status_code == 404, (uid, path)
    step(client, VET, cid, "acknowledge")
    step(client, VET, cid, "request-information", {"text": "When?"})
    assert step(client, VET, cid, "information", {"text": "x"}).status_code == 403
    assert step(client, VET, cid, "request-information", {"text": "Again?"}).status_code == 409
    assert step(client, OWNER, cid, "evidence", {"links": [{"type": "bank", "id": "x"}]}).status_code == 422


def test_cases_that_cannot_work_are_refused_at_intake(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    assert open_case(client).status_code == 409
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "paid", "provider_user_id": OWNER}})
    assert open_case(client).status_code == 422
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"provider_user_id": VET, "items": ["junk", "x"]}})
    assert open_case(client, lines=[{"index": 1}]).status_code == 422
    assert db.dispute_cases.count_documents({}) == 0


def test_rows_from_another_writer_are_refused_not_a_500(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.dispute_cases.insert_one({"id": "dsp_cb", "kind": "chargeback", "status": "submitted", "opened_by": OWNER,
                                 "respondent_user_id": VET, "invoice_id": "pinv_dc1"})
    # A chargeback is never this module's row (Finance writes them, FF-34-R005): refused, not a 500.
    assert step(client, VET, "dsp_cb", "acknowledge").status_code == 404
    assert step(client, OWNER, "dsp_cb", "evidence", {"note": "x"}).status_code == 404
    db.dispute_cases.insert_one({"id": "dsp_ai", "kind": "invoice_dispute", "status": "awaiting_information",
                                 "version": 1, "opened_by": OWNER, "respondent_user_id": VET})
    assert step(client, OWNER, "dsp_ai", "information", {"text": "x"}).status_code == 409
    db.dispute_cases.update_one({"id": "dsp_ai"}, {"$set": {"information_requests": [
        {"question": "q", "answer": "already answered"}]}})
    assert step(client, OWNER, "dsp_ai", "information", {"text": "x"}).status_code == 409
    db.dispute_cases.insert_one({"id": "dsp_bad", "kind": "invoice_dispute", "status": "under_review", "version": 1,
                                 "opened_by": OWNER, "respondent_user_id": VET,
                                 "outcome": {"state": "proposed", "resolution": "maybe",
                                             "obligation_treatment": "no_change"}})
    assert step(client, OWNER, "dsp_bad", "outcome/accept").status_code == 409


def test_evidence_is_capped_per_case(client, isolated_app_database, enabled, monkeypatch):
    from core import dispute_cases as dc
    monkeypatch.setattr(dc, "MAX_EVIDENCE", 2)
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    for _ in range(2):
        assert step(client, OWNER, cid, "evidence", {"note": "x"}).status_code == 200
    assert step(client, OWNER, cid, "evidence", {"note": "x"}).status_code == 409


def test_payment_reminders_skip_an_invoice_an_open_case_holds(monkeypatch):
    import asyncio
    from datetime import date

    from routes.service_provider_payments import build_router
    from tests.test_provider_payments import _Collection
    from tests.test_provider_recurring_invoices import _db
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes")
    db = _db()
    db.dispute_cases = _Collection([{"id": "dsp_1", "invoice_id": "pinv-1", "protective_hold": True}])
    db.provider_invoices.rows.append({"id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1",
                                      "provider_user_id": "vet-1", "provider_name": "Dr. Vet", "horse_id": "horse-1",
                                      "horse_name": "Bella", "total": 120.0, "status": "open",
                                      "due_date": "2026-10-20"})

    async def gcu():
        return None
    run = build_router(db=db, get_current_user=gcu).run_invoice_automation
    assert asyncio.run(run(date(2026, 10, 17)))["reminders"]["reminders_sent"] == 0     # held: no reminder
    db.dispute_cases.rows[0]["protective_hold"] = False                                 # the case closed
    assert asyncio.run(run(date(2026, 10, 17)))["reminders"]["reminders_sent"] == 1


def test_concurrent_opens_on_one_line_hold_it_once(client, isolated_app_database, enabled):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    open_case(client, kind="service_complaint", lines=[])          # creates the indexes first
    with ThreadPoolExecutor(5) as pool:
        codes = sorted(pool.map(lambda _: open_case(client).status_code, range(5)))
    assert codes.count(201) == 1 and set(codes) <= {201, 409}, codes
    assert db.dispute_cases.count_documents({"protective_hold": True}) == 1


def test_a_refund_correction_is_the_right_size_made_after_acceptance_and_used_once(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    early = refund_action(db, aid="pba_early", when="2020-01-01T00:00:00+00:00")
    cid = open_case(client).json()["id"]
    second = open_case(client, lines=[{"index": 0, "amount": 10}]).json()["id"]
    for case, amount in ((cid, 15), (second, 10)):
        to_review(client, case)
        step(client, VET, case, "outcome", dict(PARTIAL, amount=amount))
        step(client, OWNER, case, "outcome/accept")
    small = refund_action(db, aid="pba_small", cents=1)
    for link in (early, small):
        assert step(client, VET, cid, "correction", {"links": [link]}).status_code == 422
    good = refund_action(db, aid="pba_good", cents=1500)       # made after both cases were accepted
    assert step(client, VET, cid, "correction", {"links": [good]}).json()["status"] == "partially_resolved"
    assert step(client, VET, second, "correction", {"links": [good]}).status_code == 422     # already used


def test_a_treatment_the_invoice_cannot_take_is_refused_when_proposed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    void = {"resolution": "full", "obligation_treatment": "void", "summary": "Void it"}
    assert step(client, VET, cid, "outcome", void).status_code == 409                        # paid: refund instead
    assert step(client, VET, cid, "outcome", dict(PARTIAL, amount=None)).status_code == 422  # a refund names its amount
    assert step(client, VET, cid, "outcome", dict(PARTIAL, amount=999)).status_code == 422   # more than the total
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 409                     # unpaid: no refund
    assert step(client, VET, cid, "outcome", dict(void, amount=5)).status_code == 422
    assert step(client, VET, cid, "outcome", void).status_code == 200


def test_the_payer_can_say_a_correction_was_not_done(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    step(client, VET, cid, "outcome", dict(PARTIAL, obligation_treatment="credit"))
    step(client, OWNER, cid, "outcome/accept")
    assert step(client, OWNER, cid, "correction/reject", {"text": "early"}).status_code == 409   # nothing recorded yet
    step(client, VET, cid, "correction", {"note": "Credit of $15 on the next invoice"})
    assert step(client, VET, cid, "correction/reject", {"text": "x"}).status_code == 403
    back = step(client, OWNER, cid, "correction/reject", {"text": "No credit on my next invoice"}).json()
    assert back["treatment"]["state"] == "awaiting_correction" and back["closed_at"] is None
    assert back["treatment"]["history"][0]["note"].startswith("Credit of $15")
    assert back["protective_hold"] is True
    again = step(client, VET, cid, "correction", {"note": "Credit applied on invoice 42"}).json()
    assert again["treatment"]["state"] == "awaiting_confirmation"
    assert again["treatment"]["history"][0]["reason"] == "No credit on my next invoice"


def test_a_replayed_open_writes_one_audit_row_and_a_reused_id_for_another_case_is_refused(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    first = open_case(client, operation_id="op-9")
    again = open_case(client, operation_id="op-9")
    assert again.status_code == 201 and again.json()["id"] == first.json()["id"]
    assert db.audit_log.count_documents({"action": "dispute_case.opened"}) == 1
    assert open_case(client, operation_id="op-9", kind="service_complaint", lines=[]).status_code == 409
    assert open_case(client, operation_id="op-9", lines=[{"index": 0}]).status_code == 409   # same id, other lines


def test_a_verified_link_upgrades_a_partys_earlier_copy(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    step(client, OWNER, cid, "evidence", {"links": [{"type": "billing_action", "id": "pba_later"}]})
    to_review(client, cid)
    step(client, VET, cid, "outcome", PARTIAL)
    step(client, OWNER, cid, "outcome/accept")
    link = refund_action(db, aid="pba_later")
    closed = step(client, VET, cid, "correction", {"links": [link]}).json()
    copies = [x for x in closed["links"] if x["id"] == "pba_later"]
    assert copies == [{"type": "billing_action", "id": "pba_later", "verified": True, "asserted_by": None}]


def test_a_withdrawn_case_marks_a_pending_correction_withdrawn(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    step(client, VET, cid, "outcome", PARTIAL)
    step(client, OWNER, cid, "outcome/accept")
    out = step(client, OWNER, cid, "withdraw").json()
    assert out["status"] == "withdrawn" and out["treatment"]["state"] == "withdrawn"


def test_concurrent_corrections_cannot_share_one_refund(client, isolated_app_database, enabled):
    from concurrent.futures import ThreadPoolExecutor
    db = seed(isolated_app_database)
    cases = [open_case(client, lines=[{"index": i, "amount": 15}]).json()["id"] for i in (0, 1)]
    for cid in cases:
        to_review(client, cid)
        step(client, VET, cid, "outcome", PARTIAL)
        step(client, OWNER, cid, "outcome/accept")
    one = refund_action(db, aid="pba_one", cents=1500)
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda cid: step(client, VET, cid, "correction", {"links": [one]}).status_code, cases))
    assert codes == [200, 422], codes
    assert db.dispute_cases.count_documents({"status": "partially_resolved"}) == 1
    assert db.dispute_cases.count_documents({"protective_hold": True}) == 1


def test_an_outcome_the_invoice_can_no_longer_take_goes_back_to_review(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    void = {"resolution": "full", "obligation_treatment": "void", "summary": "Void it"}
    step(client, VET, cid, "outcome", void)
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "paid"}})      # paid before accepting
    assert step(client, OWNER, cid, "outcome/accept").status_code == 409
    step(client, OWNER, cid, "outcome/appeal", {"text": "Paid it meanwhile"})
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    step(client, VET, cid, "outcome", void)
    step(client, OWNER, cid, "outcome/accept")
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "paid"}})      # paid after accepting
    # The void route refuses a paid invoice, so no void can be linked now; the case would be stuck without reopen.
    assert step(client, OWNER, cid, "outcome/reopen", {"text": " "}).status_code == 422
    back = step(client, OWNER, cid, "outcome/reopen", {"text": "I paid before the void was done"}).json()
    assert back["outcome"] is None and back["treatment"] is None and back["protective_hold"] is True
    assert back["outcome_history"][-1]["state"] == "reopened"
    assert step(client, OWNER, cid, "outcome/reopen", {"text": "again"}).status_code == 409
    assert step(client, VET, cid, "outcome", PARTIAL).status_code == 200                  # a refund now fits
    step(client, OWNER, cid, "outcome/accept")
    # Feasible: the provider cannot back out of what the payer accepted; the payer can.
    assert step(client, VET, cid, "outcome/reopen", {"text": "changed my mind"}).status_code == 409
    assert step(client, OWNER, cid, "outcome/reopen", {"text": "I would rather a credit"}).status_code == 200


def test_line_less_holds_do_not_collide(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    open_case(client, kind="service_complaint", lines=[])       # creates the indexes
    for n in (1, 2):
        db.dispute_cases.insert_one({"id": f"dsp_cb{n}", "kind": "chargeback", "status": "submitted",
                                     "invoice_id": "pinv_dc1", "protective_hold": True, "version": 1})
    assert db.dispute_cases.count_documents({"kind": "chargeback"}) == 2
    assert open_case(client).status_code == 201                  # a line hold still works beside them


# --- FF-46-R010: service complaints settled by separate remedies ----------------------------------

def visit_seed(db, *, created="2020-01-01T00:00:00+00:00", vid="pvis_dc1"):
    if not db.horses.find_one({"id": "dc-h1"}):
        db.horses.insert_one({"id": "dc-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER})
    db.provider_visits.insert_one({"id": vid, "provider_user_id": VET, "provider_name": "Dr Vet", "barn_id": BARN,
                                   "horse_ids": ["dc-h1"], "status": "planned", "results": [], "created_at": created})
    return vid


def complaint(client, uid=OWNER, **over):
    body = {"kind": "service_complaint", "visit_id": "pvis_dc1", "summary": "The farrier left a nail in the hoof"}
    body.update(over)
    return client.post("/api/disputes", headers=h(uid), json=body)


def remedy(client, cid, **body):
    return client.post(f"/api/disputes/{cid}/remedies", headers=h(VET), json=body)


def decide_r(client, cid, rid, decision="accept", uid=OWNER, **extra):
    return client.post(f"/api/disputes/{cid}/remedies/{rid}/decision", headers=h(uid),
                       json={"decision": decision, **extra})


def test_a_complaint_about_a_visit_is_filed_by_an_owner_of_a_horse_on_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    case = complaint(client)
    assert case.status_code == 201, case.text
    row = case.json()
    assert row["source"] == "provider_visit" and row["respondent_user_id"] == VET and row["horse_id"] == "dc-h1"
    assert {"type": "provider_visit", "id": "pvis_dc1", "verified": True, "asserted_by": None} in row["links"]
    assert row["protective_hold"] is False
    assert complaint(client, uid=OTHER_OWNER).status_code == 404
    assert complaint(client, kind="invoice_dispute").status_code == 404      # only a complaint is visit-linked


def test_a_complaint_is_settled_by_remedies_each_accepted_separately(
        client, isolated_app_database, enabled, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "disputes,provider_visits")
    db = seed(isolated_app_database)
    visit_seed(db)
    before = db.provider_visits.find_one({"id": "pvis_dc1"}, {"_id": 0})
    cid = complaint(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    step(client, VET, cid, "review")
    step(client, VET, cid, "response", {"text": "I will look at it"})
    r = step(client, VET, cid, "outcome", PARTIAL)
    assert r.status_code == 409 and "remedies" in r.json()["detail"]              # remedies, not an outcome
    sorry = remedy(client, cid, kind="apology", detail="I am sorry; I should have checked the hoof").json()
    rework = remedy(client, cid, kind="rework", detail="I will come back to re-shoe at no charge").json()
    rid_sorry, rid_rework = sorry["remedies"][0]["id"], rework["remedies"][1]["id"]
    assert step(client, OWNER, cid, "close").status_code == 409                 # two remedies still undecided
    assert decide_r(client, cid, rid_sorry).json()["remedies"][0]["state"] == "done"
    assert decide_r(client, cid, rid_sorry).status_code == 409                   # decided once
    assert decide_r(client, cid, rid_rework).json()["remedies"][1]["state"] == "accepted"
    assert step(client, OWNER, cid, "close").status_code == 409                 # the rework is still owed
    fulfil = f"/api/disputes/{cid}/remedies/{rid_rework}/fulfil"
    old = {"links": [{"type": "provider_visit", "id": "pvis_dc1"}]}               # planned before acceptance
    assert client.post(fulfil, headers=h(VET), json=old).status_code == 422
    from datetime import datetime, timezone
    db.horses.insert_one({"id": "dc-h2", "barn_id": BARN, "name": "Other", "owner_id": OWNER})
    db.provider_visits.insert_one({"id": "pvis_other_horse", "provider_user_id": VET, "barn_id": BARN,
                                   "horse_ids": ["dc-h2"], "status": "planned",
                                   "created_at": datetime.now(timezone.utc).isoformat()})
    other = {"links": [{"type": "provider_visit", "id": "pvis_other_horse"}]}      # a new visit, wrong horse
    assert client.post(fulfil, headers=h(VET), json=other).status_code == 422
    visit_seed(db, created=datetime.now(timezone.utc).isoformat(), vid="pvis_new")
    done = client.post(fulfil, headers=h(VET), json={"links": [{"type": "provider_visit", "id": "pvis_new"}]})
    assert done.status_code == 200 and done.json()["remedies"][1]["state"] == "awaiting_confirmation"
    assert step(client, OWNER, cid, "close").status_code == 409                 # the client has not confirmed
    confirmed = client.post(f"/api/disputes/{cid}/remedies/{rid_rework}/confirm", headers=h(OWNER),
                            json={"confirmed": True})
    assert confirmed.json()["remedies"][1]["state"] == "fulfilled"
    closed = step(client, OWNER, cid, "close").json()
    assert closed["status"] == "resolved" and closed["events"][-1]["remedies"] == {
        "fulfilled": 1, "done": 1, "declined": 0, "released": 0}
    # The care record is untouched and still readable by the owner.
    assert db.provider_visits.find_one({"id": "pvis_dc1"}, {"_id": 0}) == before
    seen = client.get("/api/horses/dc-h1/provider-visits", headers=h(OWNER))
    assert seen.status_code == 200 and "pvis_dc1" in str(seen.json())


def test_a_financial_correction_goes_only_through_the_refund_or_credit_path(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    on_visit = complaint(client).json()["id"]
    step(client, VET, on_visit, "acknowledge")
    money = {"kind": "financial_correction", "detail": "Refund the shoeing", "method": "refund", "amount": 20}
    r = remedy(client, on_visit, **money)
    assert r.status_code == 409 and "invoice-linked" in r.json()["detail"]      # no invoice on a visit complaint
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    assert remedy(client, cid, **dict(money, amount=999)).status_code == 422
    assert remedy(client, cid, **dict(money, method="cash")).status_code == 422
    assert remedy(client, cid, kind="apology", detail="Sorry", amount=5).status_code == 422
    rid = remedy(client, cid, **money).json()["remedies"][0]["id"]
    decide_r(client, cid, rid)
    fulfil = f"/api/disputes/{cid}/remedies/{rid}/fulfil"
    small = refund_action(db, aid="pba_r_small", cents=100)
    assert client.post(fulfil, headers=h(VET), json={"links": [small]}).status_code == 422
    good = refund_action(db, aid="pba_r_good", cents=2000)
    out = client.post(fulfil, headers=h(VET), json={"links": [good]}).json()
    assert out["remedies"][0]["state"] == "fulfilled"
    assert {"type": "billing_action", "id": "pba_r_good", "verified": True, "asserted_by": None} in out["links"]
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    assert remedy(client, cid, **money).status_code == 409                       # unpaid: no refund


def test_a_credit_waits_for_the_client_who_may_say_it_was_not_given(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    rid = remedy(client, cid, kind="financial_correction", detail="Credit", method="credit", amount=10).json()[
        "remedies"][0]["id"]
    decide_r(client, cid, rid)
    fulfil = f"/api/disputes/{cid}/remedies/{rid}/fulfil"
    confirm = f"/api/disputes/{cid}/remedies/{rid}/confirm"
    assert client.post(fulfil, headers=h(VET), json={}).status_code == 422       # say how
    assert client.post(fulfil, headers=h(VET), json={"note": "Credit on next invoice"}).json()[
        "remedies"][0]["state"] == "awaiting_confirmation"
    assert step(client, OWNER, cid, "close").status_code == 409
    assert client.post(confirm, headers=h(OWNER), json={"confirmed": False}).status_code == 422
    back = client.post(confirm, headers=h(OWNER), json={"confirmed": False, "reason": "Not on my invoice"}).json()
    assert back["remedies"][0]["state"] == "accepted" and back["remedies"][0]["history"][0]["reason"]
    client.post(fulfil, headers=h(VET), json={"note": "Credit applied to invoice 77"})
    assert client.post(confirm, headers=h(VET), json={"confirmed": True}).status_code == 403
    confirmed = client.post(confirm, headers=h(OWNER), json={"confirmed": True}).json()
    assert confirmed["remedies"][0]["state"] == "fulfilled"
    assert step(client, OWNER, cid, "close").json()["status"] == "resolved"


def test_who_offers_and_who_decides(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    cid = complaint(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    assert client.post(f"/api/disputes/{cid}/remedies", headers=h(OWNER),
                       json={"kind": "apology", "detail": "x"}).status_code == 403
    assert remedy(client, cid, kind="refund", detail="x").status_code == 422
    rid = remedy(client, cid, kind="apology", detail="Sorry").json()["remedies"][0]["id"]
    assert decide_r(client, cid, rid, uid=VET).status_code == 403
    assert decide_r(client, cid, rid, decision="maybe").status_code == 422
    assert decide_r(client, cid, "rmd_nope").status_code == 404
    assert decide_r(client, cid, rid, decision="decline", reason="Not sincere").json()["remedies"][0][
        "state"] == "declined"
    assert step(client, OWNER, cid, "close").json()["events"][-1]["remedies"]["declined"] == 1


def test_remedies_belong_to_service_complaints(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]                                          # an invoice dispute
    step(client, VET, cid, "acknowledge")
    assert remedy(client, cid, kind="apology", detail="Sorry").status_code == 409
    assert step(client, OWNER, cid, "close").status_code == 409


def test_one_refund_settles_one_remedy_only(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    money = {"kind": "financial_correction", "detail": "Refund", "method": "refund", "amount": 20}
    ids = [remedy(client, cid, **money).json()["remedies"][i]["id"] for i in (0, 1)]
    for rid in ids:
        decide_r(client, cid, rid)
    once = refund_action(db, aid="pba_once", cents=2000)
    first = client.post(f"/api/disputes/{cid}/remedies/{ids[0]}/fulfil", headers=h(VET), json={"links": [once]})
    assert first.status_code == 200
    second = client.post(f"/api/disputes/{cid}/remedies/{ids[1]}/fulfil", headers=h(VET), json={"links": [once]})
    assert second.status_code == 422


def test_financial_remedies_together_stay_within_the_invoice(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    money = {"kind": "financial_correction", "detail": "Refund", "method": "refund", "amount": 100}
    assert remedy(client, cid, **money).status_code == 200
    assert remedy(client, cid, **money).status_code == 422                      # 200 > 150
    assert remedy(client, cid, **dict(money, amount=50)).status_code == 200      # exactly 150


def test_a_rework_visit_is_confirmed_by_the_client_and_used_once(client, isolated_app_database, enabled):
    from datetime import datetime, timezone
    db = seed(isolated_app_database)
    visit_seed(db)
    cases = []
    for _ in range(2):
        cid = complaint(client).json()["id"]
        step(client, VET, cid, "acknowledge")
        rid = remedy(client, cid, kind="rework", detail="Come back").json()["remedies"][0]["id"]
        decide_r(client, cid, rid)
        cases.append((cid, rid))
    visit_seed(db, created=datetime.now(timezone.utc).isoformat(), vid="pvis_redo")
    link = {"links": [{"type": "provider_visit", "id": "pvis_redo"}]}
    (c1, r1), (c2, r2) = cases
    assert client.post(f"/api/disputes/{c1}/remedies/{r1}/fulfil", headers=h(VET), json=link).status_code == 200
    assert client.post(f"/api/disputes/{c2}/remedies/{r2}/fulfil", headers=h(VET), json=link).status_code == 422
    db.provider_visits.update_one({"id": "pvis_redo"}, {"$set": {"status": "cancelled"}})
    confirm = f"/api/disputes/{c1}/remedies/{r1}/confirm"
    assert client.post(confirm, headers=h(OWNER), json={"confirmed": True}).status_code == 409
    back = client.post(confirm, headers=h(OWNER), json={"confirmed": False, "reason": "Visit was cancelled"})
    assert back.json()["remedies"][0]["state"] == "accepted"
    # Said not done: the same remedy may link the same visit again once it happens, and it is claimed once.
    db.provider_visits.update_one({"id": "pvis_redo"}, {"$set": {"status": "planned"}})
    again = client.post(f"/api/disputes/{c1}/remedies/{r1}/fulfil", headers=h(VET), json=link)
    assert again.status_code == 200 and again.json()["remedies"][0]["state"] == "awaiting_confirmation"
    assert db.dispute_cases.find_one({"id": c1})["claimed_visit_ids"] == ["pvis_redo"]
    assert client.post(f"/api/disputes/{c2}/remedies/{r2}/fulfil", headers=h(VET), json=link).status_code == 422


def test_the_client_can_release_an_owed_remedy_and_withdrawal_marks_the_rest(client, isolated_app_database,
                                                                             enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    cid = complaint(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    rid = remedy(client, cid, kind="rework", detail="Come back").json()["remedies"][0]["id"]
    early = decide_r(client, cid, rid, decision="release", reason="not yet accepted")
    assert early.status_code == 409                                              # only an owed remedy is released
    decide_r(client, cid, rid)
    assert decide_r(client, cid, rid, decision="release").status_code == 422    # say why
    released = decide_r(client, cid, rid, decision="release", reason="The farrier has retired").json()
    assert released["remedies"][0]["state"] == "released"
    assert step(client, OWNER, cid, "close").json()["events"][-1]["remedies"]["released"] == 1
    cid2 = complaint(client).json()["id"]
    step(client, VET, cid2, "acknowledge")
    remedy(client, cid2, kind="apology", detail="Sorry")
    rid2 = remedy(client, cid2, kind="rework", detail="Come back").json()["remedies"][1]["id"]
    decide_r(client, cid2, rid2)
    out = step(client, OWNER, cid2, "withdraw").json()
    assert [r["state"] for r in out["remedies"]] == ["withdrawn", "withdrawn"]


def test_accepting_a_refund_remedy_rechecks_the_invoice(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    rid = remedy(client, cid, kind="financial_correction", detail="Refund", method="refund", amount=10).json()[
        "remedies"][0]["id"]
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})   # refunded? no: unpaid now
    assert decide_r(client, cid, rid).status_code == 409


def test_a_credit_is_not_offered_on_a_voided_invoice(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    r = remedy(client, cid, kind="financial_correction", detail="Credit", method="credit", amount=5)
    assert r.status_code == 409


def test_a_retried_invoice_complaint_ignores_a_stray_horse(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    first = open_case(client, kind="service_complaint", lines=[], operation_id="op-h", horse_id="dc-other")
    again = open_case(client, kind="service_complaint", lines=[], operation_id="op-h", horse_id="dc-other")
    assert first.status_code == 201 and again.status_code == 201 and again.json()["id"] == first.json()["id"]


def test_a_complaint_names_a_visit_or_an_invoice_not_both(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    assert complaint(client, invoice_id="pinv_dc1").status_code == 422


# Review of 61729747, 27 Oct 2026.

def test_one_complaint_per_invoice_so_credits_stay_within_its_total(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    first = open_case(client, kind="service_complaint", lines=[])
    assert first.status_code == 201
    again = open_case(client, kind="service_complaint", lines=[], summary="A second grievance")
    assert again.status_code == 409 and "already on record" in again.json()["detail"]
    step(client, OWNER, first.json()["id"], "withdraw")
    assert open_case(client, kind="service_complaint", lines=[], summary="Filed again").status_code == 201


def test_the_one_complaint_rule_is_held_by_the_index(isolated_app_database):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import DuplicateKeyError
    from core import dispute_cases as dc
    db = isolated_app_database

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await dc.ensure_indexes(motor[db.name])
        finally:
            motor.close()
    asyncio.run(go())
    db.dispute_cases.insert_one({"id": "dsp_a", "complaint_invoice_id": "pinv_x", "claimed_visit_ids": ["pvis_x"]})
    with pytest.raises(DuplicateKeyError):
        db.dispute_cases.insert_one({"id": "dsp_b", "complaint_invoice_id": "pinv_x"})
    with pytest.raises(DuplicateKeyError):   # a concurrent fulfil on another case loses here
        db.dispute_cases.insert_one({"id": "dsp_c", "claimed_visit_ids": ["pvis_x"]})
    db.dispute_cases.insert_one({"id": "dsp_d", "complaint_invoice_id": None})
    db.dispute_cases.insert_one({"id": "dsp_e", "complaint_invoice_id": None})   # withdrawn ones do not collide


def _credit_case(client, db):
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    money = {"kind": "financial_correction", "detail": "Credit the call-out", "method": "credit", "amount": 20}
    rid = remedy(client, cid, **money).json()["remedies"][0]["id"]
    assert decide_r(client, cid, rid).status_code == 200
    return cid, rid


def test_a_credit_is_not_given_or_confirmed_on_a_voided_invoice(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = _credit_case(client, db)
    fulfil = f"/api/disputes/{cid}/remedies/{rid}/fulfil"
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    assert client.post(fulfil, headers=h(VET), json={"note": "Credited"}).status_code == 409
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    assert client.post(fulfil, headers=h(VET), json={"note": "Credited"}).status_code == 200
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    confirm = client.post(f"/api/disputes/{cid}/remedies/{rid}/confirm", headers=h(OWNER), json={"confirmed": True})
    assert confirm.status_code == 409
    assert db.dispute_cases.find_one({"id": cid})["remedies"][0]["state"] == "awaiting_confirmation"


def test_an_asserted_visit_link_does_not_use_up_the_visit(client, isolated_app_database, enabled):
    from datetime import datetime, timezone
    db = seed(isolated_app_database)
    visit_seed(db)
    cases = []
    for summary in ("One", "Two"):
        cid = complaint(client, summary=summary).json()["id"]
        step(client, VET, cid, "acknowledge")
        rid = remedy(client, cid, kind="rework", detail="Come back").json()["remedies"][0]["id"]
        decide_r(client, cid, rid)
        cases.append((cid, rid))
    now = datetime.now(timezone.utc).isoformat()
    visit_seed(db, created=now, vid="pvis_a")
    visit_seed(db, created=now, vid="pvis_b")
    (c1, r1), (c2, r2) = cases
    both = {"links": [{"type": "provider_visit", "id": "pvis_a"}, {"type": "provider_visit", "id": "pvis_b"}]}
    first = client.post(f"/api/disputes/{c1}/remedies/{r1}/fulfil", headers=h(VET), json=both)
    assert first.status_code == 200 and db.dispute_cases.find_one({"id": c1})["claimed_visit_ids"] == ["pvis_a"]
    second = client.post(f"/api/disputes/{c2}/remedies/{r2}/fulfil", headers=h(VET),
                         json={"links": [{"type": "provider_visit", "id": "pvis_b"}]})
    assert second.status_code == 200
    third = client.post(f"/api/disputes/{c2}/remedies/{r2}/fulfil", headers=h(VET),
                        json={"links": [{"type": "provider_visit", "id": "pvis_a"}]})
    assert third.status_code == 409   # already fulfilled


def test_each_remedy_step_refuses_the_other_party_first(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = _credit_case(client, db)
    # Inputs that would fail a later check (no note; a voided invoice) still get the party's 403 first.
    assert client.post(f"/api/disputes/{cid}/remedies/{rid}/fulfil", headers=h(OWNER), json={}).status_code == 403
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    assert decide_r(client, cid, rid, uid=VET).status_code == 403
    confirm = f"/api/disputes/{cid}/remedies/{rid}/confirm"
    assert client.post(confirm, headers=h(VET), json={"confirmed": True}).status_code == 403
    assert decide_r(client, cid, rid, uid=OTHER_OWNER).status_code == 404


def test_a_page_of_my_cases_is_filled_past_cases_i_can_no_longer_read(
        client, isolated_app_database, enabled, monkeypatch):
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    for n in range(12):   # the twelve newest cases are ones this person can no longer read
        db.dispute_cases.insert_one({"id": f"dsp_m{n:02d}", "opened_by": OWNER, "status": "submitted",
                                     "kind": "invoice_dispute", "created_at": f"2030-02-{n + 1:02d}T00:00:00+00:00"})
    hidden = {f"dsp_m{n:02d}" for n in range(4, 12)}
    monkeypatch.setattr(dc, "_party_given", lambda row, uid, access, designation_on: (
        None if row["id"] in hidden else "opener"))
    got = client.get("/api/disputes?limit=2", headers=h(OWNER)).json()["items"]
    assert [c["id"] for c in got] == ["dsp_m03", "dsp_m02"]
    rest = client.get("/api/disputes?limit=2&before=2030-02-03T00:00:00+00:00", headers=h(OWNER)).json()["items"]
    assert [c["id"] for c in rest] == ["dsp_m01", "dsp_m00"]


def test_cases_sharing_a_timestamp_at_a_batch_edge_are_not_skipped(
        client, isolated_app_database, enabled, monkeypatch):
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    rows = [(f"dsp_h{n}", f"2030-03-0{n + 5}T00:00:00+00:00") for n in range(5)]          # five unreadable, newer
    rows += [(f"dsp_t{n}", "2030-03-02T00:00:00+00:00") for n in range(3)]  # three readable, one instant
    rows += [("dsp_old", "2030-03-01T00:00:00+00:00")]
    for cid, at in rows:
        db.dispute_cases.insert_one({"id": cid, "opened_by": OWNER, "status": "submitted",
                                     "kind": "invoice_dispute", "created_at": at})
    monkeypatch.setattr(dc, "_party_given", lambda row, uid, access, designation_on: (
        None if row["id"].startswith("dsp_h") else "opener"))
    got = client.get("/api/disputes?limit=2", headers=h(OWNER)).json()["items"]
    assert [c["id"] for c in got] == ["dsp_t2", "dsp_t1"]


# --- rows another writer keeps in the store (Finance's chargebacks, FF-34-R005; agreed 1 Nov 2026) ----------------

def chargeback(db, cid="dsp_cb_1", status="received"):
    """A row shaped as Finance's charge.dispute.* writer leaves it: source processor, no bare invoice_id, verified
    links only, opened by the processor and answered by the invoice's provider."""
    db.dispute_cases.insert_one({
        "id": cid, "kind": "chargeback", "status": status, "version": 1, "opened_by": "processor",
        "respondent_user_id": VET, "source": "processor", "barn_id": BARN,
        "subject": {"type": "payment_intent", "id": "pi_cb_1", "label": "Card payment"},
        "links": [{"type": "stripe_dispute", "id": "dp_cb_1", "verified": True, "asserted_by": None}],
        "evidence": [], "responses": [], "information_requests": [], "events": [],
        "protective_hold": False, "created_at": "2030-01-02T00:00:00+00:00"})
    return cid


def test_another_writers_row_is_never_read_or_moved_through_these_routes(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = chargeback(db)
    for uid in (VET, OWNER):
        assert client.get(f"/api/disputes/{cid}", headers=h(uid)).status_code == 404
    for path, body in (("acknowledge", None), ("review", None), ("request-information", {"text": "Which card?"}),
                       ("response", {"text": "Delivered"}), ("evidence", {"note": "Receipt attached"}),
                       ("outcome", {**PARTIAL}), ("close", None), ("withdraw", None)):
        assert step(client, VET, cid, path, body).status_code == 404, path
    row = db.dispute_cases.find_one({"id": cid})
    assert row["status"] == "received" and row["version"] == 1 and row["events"] == [] and row["evidence"] == []


def test_another_writers_row_is_never_listed_here_and_this_modules_rows_still_are(client, isolated_app_database,
                                                                                  enabled):
    db = seed(isolated_app_database)
    chargeback(db)
    mine = open_case(client).json()["id"]
    # A chargeback with no source recorded is not this module's either (it never opens one).
    db.dispute_cases.insert_one({"id": "dsp_cb_nosrc", "kind": "chargeback", "status": "received", "version": 1,
                                 "opened_by": "processor", "respondent_user_id": VET, "links": [],
                                 "created_at": "2030-01-05T00:00:00+00:00"})
    listed = client.get("/api/disputes", headers=h(VET)).json()["items"]
    assert [c["id"] for c in listed] == [mine]


def test_the_module_says_its_routes_serve_only_its_own_rows():
    from core import dispute_cases as dc
    assert dc.ROUTES_ACT_ONLY_ON_PROVIDER_ROWS is True
    assert set(dc.OWN_SOURCES) == {"provider_invoice", "provider_visit"}
    assert dc.is_own_row({}) and dc.is_own_row({"source": "provider_visit"})       # a row from before source
    assert not dc.is_own_row({"source": "processor"}) and not dc.is_own_row({"source": "barn_invoice"})


def barn_invoice_case(db, cid="dsp_bi_1", operation_id="op-barn-0001"):
    """A row shaped as Finance's barn-invoice writer leaves it (C2): source barn_invoice, its own barn_invoice_id,
    opened by the payer, who is also a party here."""
    db.dispute_cases.insert_one({
        "id": cid, "kind": "invoice_dispute", "status": "submitted", "version": 1, "opened_by": OWNER,
        "respondent_user_id": "dc-trainer", "source": "barn_invoice", "barn_invoice_id": "inv_barn_1",
        "barn_id": BARN, "operation_id": operation_id, "summary": "Finance's own case",
        "links": [], "evidence": [], "responses": [], "information_requests": [], "events": [],
        "protective_hold": True, "created_at": "2030-01-03T00:00:00+00:00"})
    return cid


def test_the_opener_of_another_writers_row_neither_reads_lists_nor_replays_it_here(client, isolated_app_database,
                                                                                  enabled):
    db = seed(isolated_app_database)
    cid = barn_invoice_case(db)
    assert client.get(f"/api/disputes/{cid}", headers=h(OWNER)).status_code == 404
    assert client.get("/api/disputes", headers=h(OWNER)).json()["items"] == []
    for path in ("evidence", "withdraw"):
        assert step(client, OWNER, cid, path, {"note": "x"} if path == "evidence" else None).status_code == 404
    replay = open_case(client, operation_id="op-barn-0001")      # the same operation id as Finance's row
    assert replay.status_code == 404 and "Finance's own case" not in replay.text
    assert db.dispute_cases.count_documents({}) == 1


def test_line_holds_and_held_invoices_count_only_this_modules_cases(client, isolated_app_database, enabled):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    # Another writer's row that happens to name a provider invoice and hold it: it holds nothing here.
    db.dispute_cases.insert_one({"id": "dsp_other", "kind": "chargeback", "status": "received", "version": 1,
                                 "opened_by": "processor", "respondent_user_id": VET, "source": "processor",
                                 "invoice_id": "pinv_dc1", "protective_hold": True, "lines": [{"index": 1,
                                 "disputed_amount": 50}], "links": [], "created_at": "2030-01-04T00:00:00+00:00"})

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            return await dc.held_invoice_ids(mdb, ["pinv_dc1"]), await dc.disputed_amounts(mdb, "pinv_dc1")
        finally:
            motor.close()
    assert asyncio.run(go()) == (set(), {})
    assert not dc.is_own_row({"kind": "chargeback", "source": "provider_invoice"})


def test_a_step_answers_the_case_as_its_reader_may_see_it(client, isolated_app_database, enabled, monkeypatch):
    """Every step ``_act`` drives answers through ``for_reader``, as ``get`` and ``mine`` do. Only the payer or the
    invoice's provider can take a step and each reads the whole case, so the answer is the same row today; the
    point is that a rule added to ``for_reader`` also covers what a step returns."""
    from core import dispute_cases as dc
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    real, asked = dc.for_reader, []

    def marked(row, party, uid):
        asked.append((row.get("status"), party, uid))
        return {**real(row, party, uid), "read_as": party}

    monkeypatch.setattr(dc, "for_reader", marked)
    r = step(client, VET, cid, "acknowledge")
    assert r.status_code == 200, r.text
    assert r.json().get("read_as") == "respondent"       # the answer came through for_reader
    assert ("received", "respondent", VET) in asked      # and it was the case after the write that was shown
    assert r.json()["status"] == "received"


# Server fences (B28d's known limits, 14 Dec 2026): Accept and Confirm name what they confirm, and evidence and
# responses carry a request id, so a request that arrives after the case moved on cannot act on something else, or
# add the same thing twice.

def test_an_accept_names_the_proposal_it_read_and_a_newer_one_is_not_accepted_for_it(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    read = step(client, VET, cid, "outcome", PARTIAL).json()["outcome"]["at"]
    step(client, OWNER, cid, "outcome/appeal", {"text": "The whole line should be refunded"})
    newer = step(client, VET, cid, "outcome", dict(PARTIAL, amount=30, summary="Refund the vaccine line")).json()
    refused = step(client, OWNER, cid, "outcome/accept", {"proposal_at": read})
    assert refused.status_code == 409 and refused.json()["detail"] == \
        "A newer proposal replaced the one you read; nothing was accepted."
    held = db.dispute_cases.find_one({"id": cid})
    assert held["version"] == newer["version"] and held["outcome"]["state"] == "proposed"
    assert db.audit_log.count_documents({"action": "dispute_case.outcome_accepted"}) == 0
    accepted = step(client, OWNER, cid, "outcome/accept", {"proposal_at": newer["outcome"]["at"]})
    assert accepted.status_code == 200 and accepted.json()["outcome"]["state"] == "accepted"
    assert accepted.json()["outcome"]["amount"] == 30


def test_a_proposal_that_lands_between_an_accepts_two_reads_is_not_accepted_for_the_one_it_names(
        client, isolated_app_database, enabled, monkeypatch):
    # accept_outcome reads the case to check the invoice, then _act reads it again and fences the write on that second
    # read. The proposal is replaced between the two, so the first read still shows the one named: only the check on
    # the row the write is fenced on can refuse.
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    read = step(client, VET, cid, "outcome", PARTIAL).json()["outcome"]["at"]
    real_get, reads = dc.get, []

    async def replaced_after_the_first_read(dbx, user, case_id):
        row = await real_get(dbx, user, case_id)
        reads.append((row.get("outcome") or {}).get("at"))
        if len(reads) == 1:   # as an appeal and a new proposal leave it: two versions on, another time and amount
            db.dispute_cases.update_one({"id": case_id}, {
                "$set": {"outcome.at": "newer", "outcome.amount": 30}, "$inc": {"version": 2}})
        return row
    monkeypatch.setattr(dc, "get", replaced_after_the_first_read)
    refused = step(client, OWNER, cid, "outcome/accept", {"proposal_at": read})
    assert reads == [read, "newer"]
    assert refused.status_code == 409 and refused.json()["detail"] == \
        "A newer proposal replaced the one you read; nothing was accepted."
    held = db.dispute_cases.find_one({"id": cid})["outcome"]
    assert held["state"] == "proposed" and held["amount"] == 30
    assert db.audit_log.count_documents({"action": "dispute_case.outcome_accepted"}) == 0


def test_an_accept_of_a_replaced_proposal_says_so_even_when_the_invoice_cannot_take_the_newer_one(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "open"}})
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    read = step(client, VET, cid, "outcome", dict(PARTIAL, obligation_treatment="credit")).json()["outcome"]["at"]
    step(client, OWNER, cid, "outcome/appeal", {"text": "The whole invoice should be voided"})
    void = {"resolution": "full", "obligation_treatment": "void", "summary": "Void it"}
    newer = step(client, VET, cid, "outcome", void).json()["outcome"]["at"]
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "paid"}})      # paid before accepting
    refused = step(client, OWNER, cid, "outcome/accept", {"proposal_at": read})
    assert refused.status_code == 409 and refused.json()["detail"] == \
        "A newer proposal replaced the one you read; nothing was accepted."
    named = step(client, OWNER, cid, "outcome/accept", {"proposal_at": newer})             # the one pending, named
    assert named.status_code == 409 and named.json()["detail"].startswith(
        "The invoice can no longer take this outcome: ")


def test_a_confirm_names_the_correction_it_read_and_a_newer_one_is_not_confirmed_for_it(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    step(client, VET, cid, "outcome", dict(PARTIAL, obligation_treatment="credit"))
    step(client, OWNER, cid, "outcome/accept")
    read = step(client, VET, cid, "correction", {"note": "Credit on the next invoice"}).json()["treatment"]
    assert step(client, OWNER, cid, "correction/reject", {"text": "No credit shows"}).status_code == 200
    newer = step(client, VET, cid, "correction", {"note": "Credit of $15 applied today"}).json()
    refused = step(client, OWNER, cid, "correction/confirm", {"correction_at": read["recorded_at"]})
    assert refused.status_code == 409 and refused.json()["detail"] == \
        "A newer correction replaced the one you read; nothing was confirmed."
    held = db.dispute_cases.find_one({"id": cid})
    assert held["version"] == newer["version"] and held["treatment"]["state"] == "awaiting_confirmation"
    closed = step(client, OWNER, cid, "correction/confirm", {"correction_at": newer["treatment"]["recorded_at"]})
    assert closed.status_code == 200 and closed.json()["treatment"]["state"] == "confirmed"


def test_a_repeated_evidence_request_adds_one_item_and_one_audit_row(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    first = step(client, OWNER, cid, "evidence", {"note": "Photo of the vial", "request_id": "ev-1"})
    again = step(client, OWNER, cid, "evidence", {"note": "Photo of the vial", "request_id": "ev-1"})
    assert first.status_code == again.status_code == 200
    assert again.json()["version"] == first.json()["version"] and len(again.json()["evidence"]) == 1
    assert "_replayed" not in again.json()
    assert db.audit_log.count_documents({"action": "dispute_case.evidence"}) == 1
    other = step(client, OWNER, cid, "evidence", {"note": "Photo of the vial", "request_id": "ev-2"})
    assert len(other.json()["evidence"]) == 2                 # another request id is another piece of evidence
    for held in (3, 4):                                       # without an id, as before: every send adds one
        plain = step(client, OWNER, cid, "evidence", {"note": "No id"})
        assert plain.status_code == 200 and len(plain.json()["evidence"]) == held


def test_a_repeated_response_adds_one_response(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    first = step(client, VET, cid, "response", {"text": "One dose only", "request_id": "rs-1"})
    again = step(client, VET, cid, "response", {"text": "One dose only", "request_id": "rs-1"})
    assert first.status_code == again.status_code == 200
    assert [r["text"] for r in again.json()["responses"]] == ["The vaccine was given on the day", "One dose only"]
    assert db.audit_log.count_documents({"action": "dispute_case.response"}) == 2   # to_review's and this one


def test_a_request_id_repeats_only_its_own_senders_request(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    step(client, OWNER, cid, "evidence", {"note": "The payer's", "request_id": "same"})
    theirs = step(client, VET, cid, "evidence", {"note": "The provider's", "request_id": "same"})
    assert [e["note"] for e in theirs.json()["evidence"]] == ["The payer's", "The provider's"]
    assert step(client, OTHER_VET, cid, "evidence", {"note": "x", "request_id": "same"}).status_code in (403, 404)


def test_a_repeat_after_the_case_moved_on_answers_the_case_and_writes_nothing(client, isolated_app_database,
                                                                              enabled):
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    step(client, OWNER, cid, "evidence", {"note": "Photo of the vial", "request_id": "ev-1"})
    closed = step(client, OWNER, cid, "withdraw").json()
    again = step(client, OWNER, cid, "evidence", {"note": "Photo of the vial", "request_id": "ev-1"})
    assert again.status_code == 200 and again.json()["status"] == "withdrawn"
    assert db.dispute_cases.find_one({"id": cid})["version"] == closed["version"]
    assert step(client, OWNER, cid, "evidence", {"note": "New", "request_id": "ev-2"}).status_code == 409


def test_a_repeat_that_loses_the_race_to_its_own_first_copy_answers_the_case(client, isolated_app_database, enabled,
                                                                             monkeypatch):
    # The first copy is written after _act's read and before its version-fenced write, so the write misses and the
    # case is read again; that read finds the first copy, which answers. respond reads the case only inside _act, so
    # the one read patched here is the one the write is fenced on, and the check before the write cannot see the copy.
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    cid = open_case(client).json()["id"]
    to_review(client, cid)
    audits = db.audit_log.count_documents({"action": "dispute_case.response"})
    real_get, reads = dc.get, []

    async def first_copy_lands(dbx, user, case_id):
        row = await real_get(dbx, user, case_id)
        reads.append(case_id)
        if len(reads) == 1:
            db.dispute_cases.update_one({"id": case_id}, {
                "$push": {"responses": {"text": "One dose only", "by": VET, "at": "x", "request_id": "rs-1"}},
                "$inc": {"version": 1}})
        return row
    monkeypatch.setattr(dc, "get", first_copy_lands)
    r = step(client, VET, cid, "response", {"text": "One dose only", "request_id": "rs-1"})
    assert r.status_code == 200, r.text
    assert reads == [cid]
    assert "_replayed" not in r.json()
    assert [x["text"] for x in r.json()["responses"]] == ["The vaccine was given on the day", "One dose only"]
    assert len(db.dispute_cases.find_one({"id": cid})["responses"]) == 2
    assert db.audit_log.count_documents({"action": "dispute_case.response"}) == audits


# The same fences on a complaint's remedies (FF-46-R010): an offer sent again after a lost answer adds one remedy, and
# a record of one adds one record. The client's answers name the record they read, so one sent from an old page is not
# taken for a newer one.

def accepted_remedy(client, db, **offer):
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    body = {"kind": "financial_correction", "detail": "Credit", "method": "credit", "amount": 10, **offer}
    rid = remedy(client, cid, **body).json()["remedies"][0]["id"]
    assert decide_r(client, cid, rid).status_code == 200
    return cid, rid


def test_a_repeated_remedy_offer_adds_one_remedy_and_one_audit_row(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    cid = complaint(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    first = remedy(client, cid, kind="apology", detail="I am sorry", request_id="rm-1")
    again = remedy(client, cid, kind="apology", detail="I am sorry", request_id="rm-1")
    assert first.status_code == again.status_code == 200
    assert again.json()["version"] == first.json()["version"] and len(again.json()["remedies"]) == 1
    assert "_replayed" not in again.json()
    assert db.audit_log.count_documents({"action": "dispute_case.remedy_offered"}) == 1
    other = remedy(client, cid, kind="apology", detail="I am sorry", request_id="rm-2")
    assert len(other.json()["remedies"]) == 2                 # another request id is another offer
    for held in (3, 4):                                       # without an id, as before: every send adds one
        plain = remedy(client, cid, kind="apology", detail="No id")
        assert plain.status_code == 200 and len(plain.json()["remedies"]) == held


def test_a_repeated_offer_answers_the_case_after_it_was_decided_and_closed(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    visit_seed(db)
    cid = complaint(client).json()["id"]
    step(client, VET, cid, "acknowledge")
    rid = remedy(client, cid, kind="apology", detail="I am sorry", request_id="rm-1").json()["remedies"][0]["id"]
    decide_r(client, cid, rid)
    closed = step(client, OWNER, cid, "close").json()
    again = remedy(client, cid, kind="apology", detail="I am sorry", request_id="rm-1")
    assert again.status_code == 200 and again.json()["status"] == "resolved"
    assert [r["state"] for r in again.json()["remedies"]] == ["done"]
    assert db.dispute_cases.find_one({"id": cid})["version"] == closed["version"]
    assert remedy(client, cid, kind="apology", detail="New", request_id="rm-2").status_code == 409


def test_a_repeated_offer_is_answered_even_when_the_invoice_was_voided_since(client, isolated_app_database, enabled):
    # The invoice is checked before the write, so a repeat has to be known before that check: the first copy landed.
    db = seed(isolated_app_database)
    cid = open_case(client, kind="service_complaint", lines=[]).json()["id"]
    step(client, VET, cid, "acknowledge")
    money = {"kind": "financial_correction", "detail": "Credit", "method": "credit", "amount": 20}
    assert remedy(client, cid, **money, request_id="rm-1").status_code == 200
    db.provider_invoices.update_one({"id": "pinv_dc1"}, {"$set": {"status": "void"}})
    again = remedy(client, cid, **money, request_id="rm-1")
    assert again.status_code == 200 and len(again.json()["remedies"]) == 1
    assert remedy(client, cid, **money, request_id="rm-2").status_code == 409
    # The repeat is still answered only to the provider whose offer it was.
    assert client.post(f"/api/disputes/{cid}/remedies", headers=h(OWNER),
                       json={**money, "request_id": "rm-1"}).status_code == 403
    assert client.post(f"/api/disputes/{cid}/remedies", headers=h(OTHER_VET),
                       json={**money, "request_id": "rm-1"}).status_code in (403, 404)


@pytest.mark.parametrize("sent", ["offer", "record"])
def test_a_remedy_send_that_loses_the_race_to_its_own_first_copy_answers_the_case(
        client, isolated_app_database, enabled, monkeypatch, sent):
    # An offer and a record read the case themselves before _act reads it. The first copy is written after that second
    # read, so neither check before the write can see it: the version-fenced write misses, and the next read answers.
    from core import dispute_cases as dc
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)
    if sent == "offer":
        path, body = "remedies", {"kind": "apology", "detail": "Sorry", "request_id": "race-1"}
        copy = {"$push": {"remedies": {"id": "rmd_first", "kind": "apology", "detail": "Sorry", "state": "offered",
                                       "offered_by": VET, "offered_at": "x", "request_id": "race-1"}}}
    else:
        path, body = f"remedies/{rid}/fulfil", {"note": "Credit applied", "request_id": "race-1"}
        copy = {"$set": {"remedies.0.state": "awaiting_confirmation", "remedies.0.fulfilled_at": "x",
                         "remedies.0.note": "Credit applied", "remedies.0.fulfil_request_id": "race-1"}}
    actions = {"$in": ["dispute_case.remedy_offered", "dispute_case.remedy_fulfilled"]}
    audits = db.audit_log.count_documents({"action": actions})
    real_get, reads = dc.get, []

    async def first_copy_lands(dbx, user, case_id):
        row = await real_get(dbx, user, case_id)
        reads.append(case_id)
        if len(reads) == 2:
            db.dispute_cases.update_one({"id": case_id}, {**copy, "$inc": {"version": 1}})
        return row
    monkeypatch.setattr(dc, "get", first_copy_lands)
    r = client.post(f"/api/disputes/{cid}/{path}", headers=h(VET), json=body)
    assert r.status_code == 200, r.text
    assert reads == [cid, cid] and "_replayed" not in r.json()
    held = db.dispute_cases.find_one({"id": cid})
    assert held["version"] == r.json()["version"]
    assert len(held["remedies"]) == (2 if sent == "offer" else 1)
    assert held["remedies"][-1]["state"] == ("offered" if sent == "offer" else "awaiting_confirmation")
    assert db.audit_log.count_documents({"action": actions}) == audits


def test_an_answer_about_a_remedy_names_the_record_it_read(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)
    fulfil = f"/api/disputes/{cid}/remedies/{rid}/fulfil"
    confirm = f"/api/disputes/{cid}/remedies/{rid}/confirm"
    read = client.post(fulfil, headers=h(VET), json={"note": "Credit on the next invoice"}).json()["remedies"][0]
    client.post(confirm, headers=h(OWNER), json={"confirmed": False, "reason": "No credit shows"})
    newer = client.post(fulfil, headers=h(VET), json={"note": "Credit of $10 applied today"}).json()
    for answer, undone in (({"confirmed": True}, "confirmed"),
                           ({"confirmed": False, "reason": "No credit shows"}, "recorded")):
        refused = client.post(confirm, headers=h(OWNER), json={**answer, "fulfilled_at": read["fulfilled_at"]})
        assert refused.status_code == 409 and refused.json()["detail"] == \
            f"A newer record of this remedy replaced the one you read; nothing was {undone}."
    held = db.dispute_cases.find_one({"id": cid})
    assert held["version"] == newer["version"] and held["remedies"][0]["state"] == "awaiting_confirmation"
    named = client.post(confirm, headers=h(OWNER), json={
        "confirmed": True, "fulfilled_at": newer["remedies"][0]["fulfilled_at"]})
    assert named.status_code == 200 and named.json()["remedies"][0]["state"] == "fulfilled"


def test_a_release_names_the_record_it_read_and_one_made_since_is_not_released(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)
    fulfil = f"/api/disputes/{cid}/remedies/{rid}/fulfil"
    changed = "The provider recorded this remedy as done since you read it; nothing was released."

    def release(**named):
        return decide_r(client, cid, rid, decision="release", reason="Never given", **named)
    first = client.post(fulfil, headers=h(VET), json={"note": "Credit applied"}).json()["remedies"][0]
    from_none = release(fulfilled_at=None)                                        # read before anything was recorded
    assert from_none.status_code == 409 and from_none.json()["detail"] == changed
    client.post(f"/api/disputes/{cid}/remedies/{rid}/confirm", headers=h(OWNER),
                json={"confirmed": False, "reason": "No credit shows"})
    second = client.post(fulfil, headers=h(VET), json={"note": "Credit applied today"}).json()
    from_first = release(fulfilled_at=first["fulfilled_at"])                      # the same state, another record
    assert from_first.status_code == 409 and from_first.json()["detail"] == changed
    held = db.dispute_cases.find_one({"id": cid})
    assert held["version"] == second["version"] and held["remedies"][0]["state"] == "awaiting_confirmation"
    released = release(fulfilled_at=second["remedies"][0]["fulfilled_at"])
    assert released.status_code == 200 and released.json()["remedies"][0]["state"] == "released"


def test_a_release_that_does_not_say_which_record_it_read_is_not_held_to_one(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)
    client.post(f"/api/disputes/{cid}/remedies/{rid}/fulfil", headers=h(VET), json={"note": "Credit applied"})
    released = decide_r(client, cid, rid, decision="release", reason="Never given")   # not sent, which is not null
    assert released.status_code == 200 and released.json()["remedies"][0]["state"] == "released"


def test_a_release_read_before_any_record_goes_through_while_there_is_none(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)
    released = decide_r(client, cid, rid, decision="release", reason="Never given", fulfilled_at=None)
    assert released.status_code == 200 and released.json()["remedies"][0]["state"] == "released"


def test_a_repeated_record_adds_nothing_even_after_the_client_said_it_was_not_done(client, isolated_app_database,
                                                                                   enabled):
    db = seed(isolated_app_database)
    cid, rid = accepted_remedy(client, db)

    def fulfil(request_id, note="Credit applied"):
        return client.post(f"/api/disputes/{cid}/remedies/{rid}/fulfil", headers=h(VET),
                           json={"note": note, "request_id": request_id})

    def not_done():
        return client.post(f"/api/disputes/{cid}/remedies/{rid}/confirm", headers=h(OWNER),
                           json={"confirmed": False, "reason": "No credit shows"}).json()
    first = fulfil("ff-1")
    again = fulfil("ff-1")
    assert first.status_code == again.status_code == 200
    assert again.json()["version"] == first.json()["version"] and "_replayed" not in again.json()
    refused = not_done()
    late = fulfil("ff-1")                                  # the first send's repeat, after the client's answer
    assert late.status_code == 200 and late.json()["version"] == refused["version"]
    assert late.json()["remedies"][0]["state"] == "accepted"
    assert late.json()["remedies"][0]["history"][0]["reason"] == "No credit shows"
    assert db.audit_log.count_documents({"action": "dispute_case.remedy_fulfilled"}) == 1
    second = fulfil("ff-2", "Credit applied today")        # another request id is another record
    assert second.json()["remedies"][0]["state"] == "awaiting_confirmation"
    not_done()
    oldest = fulfil("ff-1")                                # known only from the remedy's history now
    assert oldest.status_code == 200 and oldest.json()["remedies"][0]["state"] == "accepted"
    assert len(oldest.json()["remedies"][0]["history"]) == 2
    plain = client.post(f"/api/disputes/{cid}/remedies/{rid}/fulfil", headers=h(VET), json={"note": "No id"})
    assert plain.json()["remedies"][0]["state"] == "awaiting_confirmation"        # without an id, as before
    assert db.audit_log.count_documents({"action": "dispute_case.remedy_fulfilled"}) == 3


def test_a_record_sent_for_one_remedy_is_not_taken_as_sent_for_another(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    cid, first = accepted_remedy(client, db)
    other = remedy(client, cid, kind="financial_correction", detail="More", method="credit", amount=5).json()[
        "remedies"][1]["id"]
    decide_r(client, cid, other)
    for rid in (first, other):
        r = client.post(f"/api/disputes/{cid}/remedies/{rid}/fulfil", headers=h(VET),
                        json={"note": "Credit applied", "request_id": "same"})
        assert r.status_code == 200
    assert [x["state"] for x in r.json()["remedies"]] == ["awaiting_confirmation", "awaiting_confirmation"]
