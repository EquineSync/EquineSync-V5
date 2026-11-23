"""FF-01-R003 (R003-3): the staff lessons list for one barn-local day.

The lead (23 Nov 2026): "an optional `day` param on staff GET /lessons, the barn's local day. Use a coarse start_time
window, then an exact local-day check". Without it the list is the newest 500 by start_time, so a barn with more than
500 future lessons booked would lose today's. A lesson's naive start is the barn's local time and a date alone is that
date (core.own_lessons.with_offset). Fixed dates only: no clock in ids, no time-of-day skips.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "ff01r003d_barn"
DAY = "2026-11-23"        # America/Denver is UTC-7 in November


def _person(db, uid="mgr", role="barn_manager"):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def seeded(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ff Day Barn", "status": "active", "timezone": "America/Denver"})
    db.horses.insert_one({"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "removed_custodian_user_ids": ["removed"]})
    db.lessons.insert_many([
        {"id": "late_on_day", "barn_id": BARN, "start_time": "2026-11-23T23:30:00-07:00"},       # 23:30 local
        {"id": "early_next_day", "barn_id": BARN, "start_time": "2026-11-24T00:30:00-07:00"},    # 00:30 the next day
        {"id": "utc_next_date", "barn_id": BARN, "start_time": "2026-11-24T06:30:00Z"},          # 23:30 local on the 23rd
        {"id": "utc_same_date", "barn_id": BARN, "start_time": "2026-11-23T06:30:00Z"},          # 23:30 local on the 22nd
        {"id": "naive_local", "barn_id": BARN, "start_time": "2026-11-23T10:00:00"},             # barn time
        {"id": "date_only", "barn_id": BARN, "start_time": "2026-11-23"},
        {"id": "date_before", "barn_id": BARN, "start_time": "2026-11-22"},
        {"id": "far_away", "barn_id": BARN, "start_time": "2026-12-01T17:00:00Z"},
        {"id": "fenced_on_day", "barn_id": BARN, "horse_id": "h_fenced", "start_time": "2026-11-23T17:00:00Z"},
        {"id": "no_start", "barn_id": BARN}])
    return db


def _ids(client, headers, **params):
    response = client.get("/api/lessons", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    return sorted(row["id"] for row in response.json())


def test_the_day_is_the_barns_local_day_across_two_utc_dates(client, seeded):
    assert _ids(client, _person(seeded), day=DAY) == [
        "date_only", "fenced_on_day", "late_on_day", "naive_local", "utc_next_date"]


def test_without_a_day_the_list_is_as_before(client, seeded):
    assert len(_ids(client, _person(seeded))) == 10


def test_the_fence_still_applies_within_the_day(client, seeded):
    assert "fenced_on_day" not in _ids(client, _person(seeded, "removed"), day=DAY)


@pytest.mark.parametrize("bad", ["23-11-2026", "2026-13-01", "today", ""])
def test_a_day_that_is_not_a_date_is_refused(client, seeded, bad):
    response = client.get("/api/lessons", headers=_person(seeded), params={"day": bad})
    assert response.status_code == 422, (bad, response.status_code)
