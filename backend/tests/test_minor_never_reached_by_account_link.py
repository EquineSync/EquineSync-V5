"""A minor is never reached through a paying-account link, even when the rider
row wrongly says adult (found by Training, 27 Oct 2026).

The rider row's own minor_status or age is not enough: the rider's date of
birth and its linked student profile must agree that the rider is an adult.
"""
from __future__ import annotations

import pytest

from test_care_editor_recovery import run_db
from test_participant_inbox_reads import seed, headers, BARN
from core import own_lessons, rider_access

PAYER = {"id": "payer-1", "barn_id": "barn-m", "role": "parent", "minor_status": "adult", "full_name": "Synthetic Payer"}


async def _seed(db):
    await db.barns.insert_one({"id": "barn-m", "status": "active"})
    await db.users.insert_one(dict(PAYER))
    await db.student_profiles.insert_many([
        {"id": "s-minor", "barn_id": "barn-m", "minor_status": "minor_13_to_17"},
        {"id": "s-adult", "barn_id": "barn-m", "minor_status": "adult"},
    ])
    await db.riders.insert_many([
        # The row says adult, but the student profile says minor.
        {"id": "r-mismatch", "barn_id": "barn-m", "minor_status": "adult", "student_profile_id": "s-minor",
         "account_user_id": "payer-1", "created_at": "2026-10-27T01:00:00+00:00"},
        # An old typed age says adult, but the date of birth says minor.
        {"id": "r-old-age", "barn_id": "barn-m", "age": 30, "birthdate": "2012-05-01",
         "account_user_id": "payer-1", "created_at": "2026-10-27T02:00:00+00:00"},
        # The profile the row points at is missing: fail closed.
        {"id": "r-missing-profile", "barn_id": "barn-m", "minor_status": "adult", "student_profile_id": "s-gone",
         "account_user_id": "payer-1", "created_at": "2026-10-27T03:00:00+00:00"},
        # Adult on every record: still reachable.
        {"id": "r-adult", "barn_id": "barn-m", "minor_status": "adult", "student_profile_id": "s-adult",
         "account_user_id": "payer-1", "created_at": "2026-10-27T04:00:00+00:00"},
        {"id": "r-adult-no-profile", "barn_id": "barn-m", "age": 40,
         "account_user_id": "payer-1", "created_at": "2026-10-27T05:00:00+00:00"},
    ])


@pytest.mark.parametrize("row, expected", [
    ({"minor_status": "minor_13_to_17", "age": 30}, False),      # the row contradicts itself
    ({"minor_status": "under_13", "age": 18}, False),
    ({"minor_status": "adult", "age": 12}, False),
    ({"minor_status": "adult", "age": "unknown"}, False),
    ({"minor_status": "adult", "age": 17, "birthdate": "2008-01-01"}, True),   # aged out: the birthdate wins
    ({"minor_status": "unknown", "age": 30}, True),                          # "unknown" is unrecorded
    ({"minor_status": "adult", "birthdate": "not-a-date"}, False),            # unreadable birthdate fails closed
    ({"age": 30, "birthdate": "2012-05-01"}, False),
    ({}, False),                                                 # nothing recorded
    ({"minor_status": "adult"}, True),
    ({"age": 25}, True),
    ({"birthdate": "1990-01-01"}, True),
])
def test_every_recorded_fact_on_the_row_must_agree(row, expected):
    async def check(db):
        assert await rider_access.adult_on_every_record(db, {"id": "r", "barn_id": "barn-m", **row}) is expected
    run_db(check)


def test_the_profile_must_be_one_current_profile_in_the_riders_barn():
    async def check(db):
        await db.student_profiles.insert_many([
            {"id": "s-archived", "barn_id": "barn-m", "minor_status": "adult", "status": "archived"},
            {"id": "s-deleted", "barn_id": "barn-m", "minor_status": "adult", "deleted_at": "2026-10-01"},
            {"id": "s-dup", "barn_id": "barn-m", "minor_status": "adult"},
            {"id": "s-dup", "barn_id": "barn-m", "minor_status": "adult"},
            {"id": "s-other-barn", "barn_id": "barn-x", "minor_status": "adult"},
            {"id": "s-ok", "barn_id": "barn-m", "minor_status": "adult"},
        ])
        base = {"id": "r", "barn_id": "barn-m", "minor_status": "adult"}
        for pid in ("s-archived", "s-deleted", "s-dup", "s-other-barn"):
            assert await rider_access.adult_on_every_record(db, {**base, "student_profile_id": pid}) is False, pid
        assert await rider_access.adult_on_every_record(db, {**base, "student_profile_id": "s-ok"}) is True
        no_barn = {"id": "r", "minor_status": "adult", "student_profile_id": "s-ok"}
        assert await rider_access.adult_on_every_record(db, no_barn) is False, "unscoped profile read fails closed"
    run_db(check)


@pytest.mark.parametrize("rider_id, expected", [
    ("r-mismatch", False), ("r-old-age", False), ("r-missing-profile", False),
    ("r-adult", True), ("r-adult-no-profile", True),
])
def test_adult_on_every_record(rider_id, expected):
    async def check(db):
        await _seed(db)
        rider = await db.riders.find_one({"id": rider_id}, {"_id": 0})
        assert await rider_access.adult_on_every_record(db, rider) is expected
    run_db(check)


def test_the_payer_sees_only_riders_who_are_adults_on_every_record():
    async def check(db):
        await _seed(db)
        seen = {r["id"] for r in await rider_access.riders_visible_to(db, dict(PAYER))}
        assert seen == {"r-adult", "r-adult-no-profile"}
    run_db(check)


def test_my_lessons_does_not_serve_a_minor_through_the_account_link(monkeypatch):
    async def check(db):
        await _seed(db)

        async def member(db_, user, uid):
            return dict(PAYER)
        monkeypatch.setattr(own_lessons.br, "member_in_context", member)
        seen = {r["id"] for r in await own_lessons.visible_riders(db, dict(PAYER))}
        assert seen == {"r-adult", "r-adult-no-profile"}
    run_db(check)


def test_my_lessons_does_not_fall_back_to_the_account_link_when_guardian_consent_is_missing(monkeypatch):
    """The payer is the minor's guardian without consent: riders_visible_to lets
    the rider through on the guardian link, own_lessons then drops it from the
    consented students, and the account link must not serve it instead."""
    async def check(db):
        await _seed(db)
        await db.guardian_links.insert_one({
            "id": "link-pending", "barn_id": "barn-m", "guardian_user_id": "payer-1", "student_profile_id": "s-minor",
            "status": "active", "consent_status": "pending", "authority_scopes": ["LESSON_PARTICIPATION"]})

        async def member(db_, user, uid):
            return dict(PAYER)
        monkeypatch.setattr(own_lessons.br, "member_in_context", member)
        candidates = {r["id"] for r in await rider_access.riders_visible_to(db, dict(PAYER))}
        assert "r-mismatch" in candidates, "the guardian branch lets the rider through"
        seen = {r["id"] for r in await own_lessons.visible_riders(db, dict(PAYER))}
        assert "r-mismatch" not in seen
    run_db(check)


def test_a_rider_with_a_minor_birthdate_cannot_be_a_non_guardian_payers_beneficiary():
    from fastapi import HTTPException
    from core import trainer_billing_authority as tba

    async def check(db):
        await _seed(db)

        async def adult(db_, user, uid):
            return dict(PAYER)
        tba.br.require_adult, real = adult, tba.br.require_adult
        try:
            with pytest.raises(HTTPException) as exc:
                await tba.subject(db, dict(PAYER), "payer-1", "rider", "r-old-age")
            assert exc.value.status_code == 409
            assert (await tba.subject(db, dict(PAYER), "payer-1", "rider", "r-adult-no-profile"))["id"] == "r-adult-no-profile"
        finally:
            tba.br.require_adult = real
    run_db(check)


def test_staff_cannot_link_a_payer_to_a_rider_whose_profile_says_minor(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    db.student_profiles.insert_one({"id": "s-minor-link", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "mismatch-rider", "barn_id": BARN, "age": 30, "minor_status": "adult",
                          "student_profile_id": "s-minor-link", "name": "Synthetic rider"})
    response = client.put("/api/riders/mismatch-rider/account", headers=headers("trainer", "trainer"),
                          json={"account_user_id": "owner"})
    assert response.status_code == 409, response.text
    assert db.riders.find_one({"id": "mismatch-rider"}).get("account_user_id") is None
