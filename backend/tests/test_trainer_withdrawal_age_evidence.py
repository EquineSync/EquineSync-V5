"""R008-a eligibility at the trainer decision and its two scoped readbacks."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from core import barn_age_corrections, billing_age, trainer_billing_authority as tba
from core.lesson_coverage_safety import _SessionDB
from .test_lesson_booking_requests import BARN, db, h, ok
from .test_trainer_proposal_withdrawal import PAYER, TRAINER, withdraw, workspace
from .test_trainer_withdrawal_reconciliation import KEY, receipt
from .test_trainer_withdrawal_visibility import DAY, GUARDIAN, MINOR, discover, first, offer


def amendment(client, first, payer, beneficiary):
    offer(client, 2, DAY.isoformat(), binding=first, payer=payer, beneficiary=beneficiary)
    row, = workspace(client, TRAINER)
    assert row["can_withdraw_proposal"] and row["current_version"] == 1
    assert [v["status"] for v in row["versions"]] == ["accepted", "pending"]
    proposed = row["versions"][1]
    assert proposed["payer_user_id"] == payer and proposed["beneficiary"] == beneficiary
    return row


def correct_age(client, db, rider_id, age):
    changed = ok(client.put(f"/api/riders/{rider_id}/age", headers=h("manager_br"), json={
        "age": age, "reason": "Correcting the age recorded at intake"}))
    client.portal.call(barn_age_corrections.drain)
    saved = db.riders.find_one({"barn_id": BARN, "id": rider_id})
    assert changed["age"] == saved["age"] == age
    assert changed["minor_status"] == saved["minor_status"] == "minor_13_to_17"


def end_subject_authority(client, db, loss):
    if loss == "corrected-rider":
        # The replacement payer is independent of this rider and has no link to this student.
        assert not db.guardian_links.find_one({"guardian_user_id": GUARDIAN, "student_profile_id": "s_b"})
        correct_age(client, db, "r_b", 16)
        assert db.riders.find_one({"id": "r_b"})["student_profile_id"] == "s_b"
        assert db.student_profiles.find_one({"id": "s_b"})["minor_status"] == "adult"
    else:
        standing = db.guardian_links.find_one({"id": "gl", "guardian_user_id": GUARDIAN,
                                              "student_profile_id": "s_m", "status": "active"})
        assert standing and db.riders.find_one({"id": "r_m"})["student_profile_id"] == "s_m"
        archived = ok(client.patch("/api/student-profiles/s_m/status", headers=h("manager_br"),
                                   json={"status": "archived"}))
        assert archived["status"] == db.student_profiles.find_one({"id": "s_m"})["status"] == "archived"
        assert db.guardian_links.find_one({"id": "gl"}) == standing


@pytest.mark.parametrize("loss", ["corrected-rider", "archived-student"])
def test_linked_subject_losing_authority_removes_offer_and_refuses_decision(client, db, first, loss):
    subject = {"kind": "rider", "id": "r_b"} if loss == "corrected-rider" else MINOR
    row = amendment(client, first, GUARDIAN, subject)
    agreement = {"id": row["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)
    end_subject_authority(client, db, loss)

    current, = workspace(client, TRAINER)
    assert current["versions"][0] == row["versions"][0]
    result = withdraw(client, row)  # exact confirmation from before the manager's edit
    assert (bool(current.get("can_withdraw_proposal")), result.status_code in (403, 404, 409)) == (False, True)
    assert db[tba.AGREEMENTS].find_one(agreement) == before
    assert not db[tba.RECEIPTS].find_one({"agreement_id": row["id"], "request_id": KEY})


@pytest.mark.parametrize("loss", ["corrected-rider", "archived-student"])
def test_linked_subject_losing_authority_hides_completed_withdrawal(client, db, first, loss):
    subject = {"kind": "rider", "id": "r_b"} if loss == "corrected-rider" else MINOR
    row = amendment(client, first, GUARDIAN, subject)
    decision = ok(withdraw(client, row))
    assert ok(receipt(client)) == decision
    before, = workspace(client, GUARDIAN)
    decided, = before["versions"]
    assert (decided["version"], decided["status"]) == (2, "withdrawn") and discover(client, GUARDIAN)
    query = {"agreement_id": row["id"], "request_id": KEY}
    saved = db[tba.RECEIPTS].find_one(query)
    agreement = db[tba.AGREEMENTS].find_one({"id": row["id"]})
    assert saved["state"] == "complete"

    end_subject_authority(client, db, loss)
    original_payer, = workspace(client, PAYER)
    assert original_payer["versions"] == [row["versions"][0]]
    lookup = receipt(client)
    visible = workspace(client, GUARDIAN)
    hint = discover(client, GUARDIAN)
    assert (lookup.status_code in (403, 404, 409), visible, hint) == (True, [], False)
    assert "state" not in lookup.json() and decided["reviewed_terms"] not in lookup.text
    assert db[tba.RECEIPTS].find_one(query) == saved and db[tba.AGREEMENTS].find_one({"id": row["id"]}) == agreement


def test_winning_payer_self_rider_correction_refuses_horse_withdrawal(client, db, first, monkeypatch):
    payer = "rider_b"
    self_rider = {"barn_id": BARN, "id": "r_b", "student_profile_id": "s_b"}
    assert db.student_profiles.find_one({"id": "s_b"})["linked_user_id"] == payer
    # Established self identity shape from test_billing_age_confirmation, distinct from a paying-account link.
    assert db.riders.update_one(self_rider, {"$set": {"user_id": payer, "age": 32}}).modified_count == 1
    horse = {"kind": "horse", "id": "withdrawal-horse"}
    db.horses.insert_one({"id": horse["id"], "barn_id": BARN, "name": "Synthetic Bay", "owner_id": payer})
    row = amendment(client, first, payer, horse)
    assert row["versions"][0]["beneficiary"] == {"kind": "rider", "id": "r_a"}
    agreement = {"id": row["id"]}
    before = db[tba.AGREEMENTS].find_one(agreement)
    positive, resume = Event(), Event()
    eligible = billing_age.eligible

    async def after_positive_read(store, person, **kwargs):
        result = await eligible(store, person, **kwargs)
        if (isinstance(store, _SessionDB) and store.session.in_transaction and person["id"] == payer
                and result and not positive.is_set()):
            source = await store.riders.find_one({**self_rider, "user_id": payer})
            assert source["minor_status"] == "adult" and source["age"] == 32
            positive.set()
            if not await asyncio.to_thread(resume.wait, 20):
                raise RuntimeError("Manager correction did not release the payer snapshot")
        return result

    monkeypatch.setattr(billing_age, "eligible", after_positive_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        withdrawing = pool.submit(withdraw, client, row)
        try:
            assert positive.wait(10), "No positive named-payer read in the withdrawal transaction"
            correct_age(client, db, "r_b", 17)
            fresh = ok(client.get("/api/billing/age-eligibility", headers=h(payer)))
            assert fresh["status"] == "review_required" and not fresh["eligible"]
            assert db.users.find_one({"id": payer})["minor_status"] == "adult"
        finally:
            resume.set()
        result = withdrawing.result(timeout=20)
    assert result.status_code in (403, 404, 409), result.text
    assert db[tba.AGREEMENTS].find_one(agreement) == before
    assert not db[tba.RECEIPTS].find_one({"agreement_id": row["id"], "request_id": KEY})


def test_withdrawal_preserves_self_declared_payer_evidence_and_original_receipt(client, db, first):
    payer = "stranger_br"
    # The ordinary parent enrollment with no age on file, before any agreement names this parent.
    assert db.users.update_one({"id": payer, "role": "parent"}, {"$unset": {"minor_status": ""}}).modified_count == 1
    assert ok(client.get("/api/billing/age-eligibility", headers=h(payer)))["can_confirm"]
    key = "withdrawal-payer-age-declaration"
    path = "/api/billing/age-confirmation"
    payload = {"request_id": key, "birthdate": "1980-04-12", "confirm_accuracy": True,
               "policy_id": billing_age.POLICY_ID}
    confirmed = ok(client.post(path, headers=h(payer), json=payload))
    original = ok(client.get(f"{path}/receipts/{key}", headers=h(payer)))
    assert original == confirmed and original["state"] == "completed"
    assert original["eligibility"]["eligible"] and original["eligibility"]["evidence_method"] == "self_declared"
    evidence = db[billing_age.COLLECTION]
    query = {"actor_id": payer, "barn_id": BARN, "policy_id": billing_age.POLICY_ID, "request_id": key}
    declaration, = list(evidence.find(query))
    assert declaration["status"] == "active" and declaration["accuracy_attested"] is True
    assert (declaration["declared_age_band"], declaration["method"]) == ("adult", "self_declared")

    row = amendment(client, first, payer, {"kind": "rider", "id": "r_b"})
    assert evidence.find_one(query) == declaration
    decision = ok(withdraw(client, row))
    assert decision["state"] == "complete" and ok(receipt(client)) == ok(withdraw(client, row)) == decision
    shown, = workspace(client, payer)
    version, = shown["versions"]
    assert (version["version"], version["status"], version["payer_user_id"]) == (2, "withdrawn", payer)
    assert ok(client.get(f"{path}/receipts/{key}", headers=h(payer))) == original
    assert list(evidence.find({"actor_id": payer, "barn_id": BARN})) == [declaration]
