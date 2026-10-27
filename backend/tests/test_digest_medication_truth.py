"""FF-29-R005 / FF-29-R008: the owner digest says only what a skip event records.

A ``task.skipped`` event carries its outcome (skipped or refused) and staff
notes. Nothing links it to a rescheduled task or a vet note, so the daily
digest and the weekly recap must not claim either.
"""
import pytest

from owner_digest import _medication_phrase, _weekly_compose_section, compose_horse_section

HORSE = {"id": "h1", "name": "Halo"}


def skip(outcome=None, title="Bute", notes=None):
    snap = {"title": title, "notes": notes}
    if outcome:
        snap["outcome"] = outcome
    return {"event_type": "task.skipped", "category": "medication", "payload_snapshot": snap}


def given(title="Bute"):
    return {"event_type": "task.completed", "category": "medication", "payload_snapshot": {"title": title}}


def all_text(*lines):
    return " ".join(lines).lower()


def test_a_plain_skip_is_reported_as_not_given_never_as_rescheduled():
    out = _medication_phrase([skip("skipped")], "Halo")
    assert out == "Halo's Bute was not given today. Your team recorded it as skipped."
    assert "reschedul" not in out.lower()


def test_a_skip_with_no_recorded_outcome_is_treated_as_skipped():
    assert _medication_phrase([skip()], "Halo", window_label="this week") == (
        "Halo's Bute was not given this week. Your team recorded it as skipped.")


def test_a_refusal_claims_no_vet_note_and_keeps_the_window():
    out = _medication_phrase([skip("refused")], "Halo", window_label="this week")
    assert out == "Halo declined Bute this week. Your team recorded it."
    assert "vet" not in out.lower()


def test_staff_notes_never_reach_the_owner_line():
    out = _medication_phrase([skip("refused", notes="Kicked the groom, call Dr. Hale")], "Halo")
    assert "kicked" not in out.lower() and "hale" not in out.lower()


def test_a_skip_alongside_completed_doses_is_still_reported_truthfully():
    out = _medication_phrase([given("Omeprazole"), skip("skipped")], "Halo")
    assert "not given" in out.lower() and "reschedul" not in out.lower()


def test_the_daily_section_carries_the_truthful_line():
    sec = compose_horse_section(HORSE, [skip("refused")], [], [])
    text = all_text(*sec["lines"])
    assert "declined bute today" in text
    assert "vet" not in text and "reschedul" not in text


def test_the_weekly_recap_counts_not_given_and_declined_separately():
    sec = _weekly_compose_section(HORSE, [skip("skipped"), skip("skipped"), skip("refused")], [])
    assert sec["lines"][0] == "Halo had 2 medication doses not given and 1 declined this week. Your team recorded each one."


def test_the_weekly_recap_with_only_refusals():
    sec = _weekly_compose_section(HORSE, [skip("refused"), skip("refused", title="Banamine")], [])
    text = all_text(*sec["lines"])
    assert text == "halo had 2 medication doses declined this week. your team recorded each one."


def test_a_skip_with_no_title_still_reads_as_a_sentence():
    assert _medication_phrase([skip("skipped", title=None)], "Halo") == (
        "A dose for Halo was not given today. Your team recorded it as skipped.")
    assert _medication_phrase([skip("refused", title=None)], "Halo") == "Halo declined a dose today. Your team recorded it."


def test_several_skips_in_a_day_are_all_counted_not_just_the_newest():
    out = _medication_phrase([skip("skipped"), skip("refused", title="Banamine"), skip("skipped", title="SmartPak")], "Halo")
    assert out == "Halo had 2 medication doses not given and 1 declined today. Your team recorded each one."


@pytest.mark.parametrize("outcome", ["partial", "issue"])
def test_a_partial_or_issue_completion_is_never_reported_as_received(outcome):
    done_partly = {"event_type": "task.completed", "category": "medication",
                   "payload_snapshot": {"title": "Bute", "outcome": outcome}}
    assert _medication_phrase([done_partly], "Halo") == "Your team recorded Halo's medications today."
    assert _medication_phrase([given("Omeprazole"), done_partly], "Halo", "this week") == (
        "Your team recorded Halo's medications this week.")
    sec = _weekly_compose_section(HORSE, [given(), done_partly], [])
    assert sec is None or "completed all" not in all_text(*sec["lines"])
    daily = compose_horse_section(HORSE, [], [given(), done_partly], [])
    assert daily is None


def test_a_done_outcome_is_still_reported_as_received():
    assert _medication_phrase([{"event_type": "task.completed", "category": "medication",
                                "payload_snapshot": {"title": "Bute", "outcome": "done"}}], "Halo") == "Halo received Bute today."
