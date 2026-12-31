"""R008-a: compare stored trainer terms without changing a version or calculating charges."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from core import agreement_lifecycle, trainer_agreement_changes
from core.trainer_agreement_lifecycle import SUBJECT, view


def version(number, status, start, end, **updates):
    return {
        "version": number, "status": status, "effective_from": start, "effective_through": end,
        "source_hash": f"reviewed-{number}", "payer_user_id": "payer",
        "beneficiary": {"kind": "rider", "id": "rider"}, "price_cents": 20000,
        "currency": "USD", "cadence": "monthly", "allowance_count": 4,
        "allowance_unit": "lesson", "allowance_period": "monthly", **updates,
    }


def agreement(*versions):
    return {"id": "agreement-a", "program_id": "program-a", "trainer_user_id": "trainer-a",
            "revision": 7, "versions": list(versions)}


def test_proposal_parties_and_changed_terms_use_the_scheduled_accepted_predecessor():
    doc = agreement(
        version(1, "accepted", "2026-01-01", "2026-06-30", payer_user_id="former"),
        version(2, "accepted", "2026-07-01", "2026-12-31", price_cents=22000),
        version(3, "pending", "2027-01-01", "2027-06-30", price_cents=25000, allowance_count=5),
    )
    original = deepcopy(doc)
    projected = view(doc, 3)
    assert (projected["id"], projected["subject_kind"], projected["subject_id"], projected["revision"]) == (
        "agreement-a", SUBJECT.kind, "program-a", 7)
    assert (projected["offeror_id"], projected["acceptor_ids"]) == ("trainer-a", ["payer"])
    assert view(doc, 1)["acceptor_ids"] == ["former"]
    assert projected["versions"][2]["beneficiary"] == {"kind": "rider", "id": "rider"}

    today = "2026-04-15"
    result = agreement_lifecycle.compare(projected, 3, today=today)
    predecessor = trainer_agreement_changes.comparison_terms(doc, 3, today)
    assert result["current_number"] == predecessor["version"] == 2
    assert (result["number"], result["status"], result["effective_from"], result["terms_hash"]) == (
        3, "proposed", "2027-01-01", "reviewed-3")
    assert result["changed"] == {
        "price_cents": {"from": 22000, "to": 25000},
        "allowance_count": {"from": 4, "to": 5},
        "ends_on": {"from": "2026-12-31", "to": "2027-06-30"},
    }
    projected["versions"][2]["beneficiary"]["id"] = "another-rider"
    assert doc == original


def test_renewal_with_unchanged_terms_reports_only_the_new_end_date():
    doc = agreement(version(1, "accepted", "2026-01-01", "2026-06-30"),
                    version(2, "pending", "2026-07-01", "2026-12-31", proration_method="by_day"))
    result = agreement_lifecycle.compare(view(doc, 2), 2, today="2026-05-01")
    assert result["current_number"] == 1
    assert result["changed"] == {"ends_on": {"from": "2026-06-30", "to": "2026-12-31"}}


def test_custom_zero_and_explicit_group_rate_are_preserved_as_reviewed_terms():
    doc = agreement(version(1, "accepted", "2026-01-01", None),
                    version(2, "pending", "2026-08-01", None, proration_method="custom",
                            custom_count=0, group_lesson_quarters=2))
    result = agreement_lifecycle.compare(view(doc, 2), 2, today="2026-06-01")
    assert result["changed"] == {
        "proration_method": {"from": "by_day", "to": "custom"},
        "custom_count": {"from": None, "to": 0},
        "group_lesson_quarters": {"from": None, "to": 2},
    }


def test_no_substitution_for_a_missing_version():
    with pytest.raises(HTTPException) as refusal:
        view(agreement(version(1, "accepted", "2026-01-01", None)), 2)
    assert refusal.value.status_code == 404
