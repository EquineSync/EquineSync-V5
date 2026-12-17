"""A recorded age band that isn't text reads as unknown (the lead, #1587 comment 7793067402).

Nothing in the app writes one, but `normalize_minor_status` called `.strip()` on whatever was stored, so a band such as
the number 15 made a reader of it fail: with IDENTITY_FEATURES=birthdate_required on, `/auth/me` answered 500 for that
account. Unknown is the conservative reading
the module already uses for anything it doesn't recognise.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.minor_safety import (MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
                               normalize_minor_status)


@pytest.mark.parametrize("value", [15, 15.0, True, ["minor_13_to_17"], {"band": "under_13"}, b"under_13", object()])
def test_a_band_that_is_not_text_reads_as_unknown(value):
    assert normalize_minor_status(value) == MINOR_STATUS_UNKNOWN


@pytest.mark.parametrize(("value", "band"), [
    (" Minor_13_To_17 ", MINOR_STATUS_MINOR_13_TO_17), ("under_13", MINOR_STATUS_UNDER_13),
    (None, MINOR_STATUS_UNKNOWN), ("", MINOR_STATUS_UNKNOWN), ("teen", MINOR_STATUS_UNKNOWN),
])
def test_text_reads_as_before(value, band):
    assert normalize_minor_status(value) == band


@pytest.mark.parametrize("switches", ["", "birthdate_required", "under_13_guardian_profiles", "terms_prompt",
                                      "birthdate_required,under_13_guardian_profiles,terms_prompt,terms_hold"])
def test_an_account_whose_band_is_not_text_can_load_its_account(client, isolated_app_database, monkeypatch, switches):
    """With birthdate_required on, /auth/me answered 500 for this account before the fix (the other cases already
    answered: rider_age_missing only tests truthiness, and terms_prompt's readable_status catches the error)."""
    monkeypatch.setenv("IDENTITY_FEATURES", switches)
    db = isolated_app_database
    db.barns.insert_one({"id": "band_barn", "name": "Band Barn", "status": "active", "owner_user_id": "band_owner"})
    db.users.insert_one({"id": "band_rider", "email": "band_rider@example.test", "full_name": "Band Rider",
                         "role": "rider", "barn_id": "band_barn", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": 15})
    try:
        me = client.get("/api/auth/me",
                        headers={"Authorization": f"Bearer {create_token('band_rider', 'rider', 'band_barn')}"})
    except AttributeError as raised:      # the test client re-raises what the app raised; a real client gets a 500
        me = raised
    assert getattr(me, "status_code", None) == 200, me
    assert me.json()["id"] == "band_rider"


@pytest.mark.parametrize(("band", "minor"), [(15, True), (["under_13"], True), (0, False), (False, False)])
def test_assist_reads_a_band_that_is_not_text_as_unknown_which_is_minor_data(band, minor):
    from core import platform_assist as assist
    try:
        answer = assist._is_minor_data({"id": "x", "minor_status": band})
    except AttributeError as raised:
        answer = raised
    assert answer is minor, answer                                      # unknown is minor data; empty is not


def test_a_sender_whose_band_is_not_text_is_not_exempt_as_a_minor_sender(monkeypatch):
    import asyncio
    from core import minor_contact_restrictions as mcr
    from test_minor_contact_restrictions import TRAINER, _capture, _db, _seed
    _capture(monkeypatch)
    db = _seed(_db())
    db.minor_contact_restrictions.rows.append({"id": "named-1", "student_profile_id": "sp-teen", "scope": "adult",
                                               "adult_user_id": "trainer-1", "barn_id": "barn-1", "status": "active"})
    try:
        hits = asyncio.run(mcr.find_violations(db, actor_user={**TRAINER, "minor_status": 15},
                                               resolved=[{"student_profile_id": "sp-teen", "user_id": "teen-1"}]))
    except AttributeError as raised:
        hits = raised
    assert isinstance(hits, list) and [h["id"] for h in hits] == ["named-1"], hits
