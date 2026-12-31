"""R008-b fixed-term review on the existing payer read."""
from datetime import date, timedelta

from core import agreement_lifecycle as lifecycle, provider_service_plans, trainer_agreement_lifecycle
from .test_lesson_booking_requests import BARN, book, db, ok
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, propose, respond, workspace


def test_payer_reads_current_term_and_only_authorized_remaining_allowance(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes,allowance_counting")
    today = date.today()
    end = (today + timedelta(days=15)).isoformat()
    ids = propose(client, "ending-review-initial", effective_from=(today - timedelta(days=40)).isoformat(),
                  effective_through=end, allowance_period="contract_term", allowance_count=4)
    row, = workspace(client, PAYER)
    assert "ending_review" not in row
    ok(respond(client, row, 1))
    def read():
        row, = workspace(client, PAYER)
        return row
    book(db, "in-term", start=end + "T12:00:00+00:00")
    day_after = (today + timedelta(days=16)).isoformat() + "T12:00:00+00:00"
    book(db, "after-term", start=day_after)
    book(db, "another-rider", rider="r_b", start=day_after)
    book(db, "another-trainer", trainer="trainer_2", start=day_after)
    summary = read()["ending_review"]
    assert summary["booked_after_end_count"] == 1
    assert summary["version"] == 1 and summary["ends_on"] == end
    assert summary["remaining_allowance"]["remaining_quarters"] == 16
    assert set(summary["remaining_allowance"]) == {"remaining_quarters", "start", "end"}
    assert "ending_review" not in workspace(client, TRAINER)[0]
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    db.lessons.update_one({"id": "after-term", "barn_id": BARN}, {"$set": {"cancelled": True}})
    assert read()["ending_review"] == {"version": 1, "ends_on": end, "booked_after_end_count": 0}
    monkeypatch.setenv("TRAINING_FEATURES", "agreement_changes")
    assert read()["ending_review"] == {"version": 1, "ends_on": end}
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting")
    assert "ending_review" not in read()
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes,allowance_counting")
    # A retained historical version is visible to its original payer after a legacy party change.
    # The later governing version belongs to the other adult.
    stored = db.trainer_billing_agreements.find_one({"id": ids["agreement_id"], "barn_id": BARN})
    prior = stored["versions"][0]
    replacement = dict(prior, version=2, effective_from=(today - timedelta(days=2)).isoformat(),
                       payer_user_id="rider_b", accepted_by="rider_b", beneficiary={"kind":"rider","id":"r_b"})
    db.trainer_billing_agreements.update_one({"_id": stored["_id"]}, {"$push":{"versions": replacement}, "$inc":{"revision": 1}})
    former = read()
    assert [v["version"] for v in former["versions"]] == [1]
    assert "ending_review" not in former


def test_recorded_reminder_and_provider_default_use_their_own_boundaries():
    version = {"number": 1, "status": "accepted", "effective_from": "2027-01-01",
               "ends_on": "2027-03-31", "terms": {"ending_soon_days": 7}}
    agreement = {"versions": [version]}
    subject = trainer_agreement_lifecycle.SUBJECT
    assert lifecycle.state_on(subject, agreement, "2027-03-23")["state"] == "active"
    assert lifecycle.state_on(subject, agreement, "2027-03-24")["state"] == "ending_soon"
    assert lifecycle.state_on(subject, agreement, "2027-04-01")["state"] == "ended"
    assert lifecycle.state_on(provider_service_plans.SUBJECT, agreement, "2027-03-01")["state"] == "ending_soon"
    assert lifecycle.state_on(provider_service_plans.SUBJECT, agreement, "2027-02-28")["state"] == "active"
