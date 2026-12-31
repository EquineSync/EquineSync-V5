"""LQ2: exercise one changed party at a time through the trainer's existing proposal route."""
from datetime import date, timedelta

import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_billing_authority import terms
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, propose, respond, workspace


@pytest.mark.parametrize(("payer", "rider"), [(PAYER, "r_b"), ("rider_b", "r_a")],
                         ids=["beneficiary-only", "payer-only"])
def test_changed_party_needs_new_agreement_only_when_enabled(client, db, monkeypatch, payer, rider):
    initial = propose(client, "original-party-agreement", effective_from=date.today().isoformat())
    original, = workspace(client, PAYER)
    ok(respond(client, original, 1))
    query = {"id": initial["agreement_id"]}
    accepted = db[tba.AGREEMENTS].find_one(query)
    assert accepted["versions"][0]["status"] == "accepted"

    def submit(request_id, agreement_id):
        payload = terms(request_id=request_id, program_id=initial["program_id"], agreement_id=agreement_id,
                        payer_user_id=payer, beneficiary={"kind": "rider", "id": rider},
                        effective_from=(date.today() + timedelta(days=30)).isoformat())
        return client.post(ROOT, headers=h(TRAINER), json=payload)

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    refused = submit("changed-party-amendment", initial["agreement_id"])
    assert refused.status_code == 422, refused.text
    assert "new agreement" in refused.json()["detail"].lower()
    assert db[tba.AGREEMENTS].find_one(query) == accepted
    assert db[tba.AGREEMENTS].count_documents({"program_id": initial["program_id"]}) == 1

    # The trainer corrects the selection in the same form, keeping its request ID.
    separate = ok(submit("changed-party-amendment", None))
    assert separate["agreement_id"] != initial["agreement_id"]
    new = next(row for row in workspace(client, payer) if row["id"] == separate["agreement_id"])
    pending, = new["versions"]
    assert (pending["version"], pending["status"], pending["payer_user_id"], pending["beneficiary"]) == (
        1, "pending", payer, {"kind": "rider", "id": rider})
    assert db[tba.AGREEMENTS].find_one(query) == accepted

    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    legacy = ok(submit("changed-party-legacy-amendment", initial["agreement_id"]))
    assert (legacy["agreement_id"], legacy["version"]) == (initial["agreement_id"], 2)
