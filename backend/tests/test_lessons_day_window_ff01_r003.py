"""FF-01-R003 (R003-3): what a staff day read of GET /lessons reads at all (the independent review of 57dc86ca).

The window is [day-2, day+3) by the written date, as a dashed date and as ISO's basic form's compact date.
test_lessons_day_ff01_r003.py holds which lessons a day lists. This file holds which starts the route reads, so a
window wider than five days fails here, though the exact local-day check would hide it from the list. Fixed dates only.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

from core.auth import create_token

BARN = "ff01r003w_barn"
DAY = "2026-11-23"


def test_the_window_reads_five_days_and_no_more(client, isolated_app_database, monkeypatch):
    import routes.operations as operations
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ff Window Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({"id": "w_mgr", "email": "w_mgr@example.test", "full_name": "W", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    # Read, though not on the 23rd: the window's first and last days, dashed and basic form.
    inside = ["2026-11-21T10:00:00", "2026-11-25T10:00:00", "20261121T10:00:00", "20261125T10:00:00"]
    # Never read: one day beyond each end, as a time and as a date alone.
    outside = ["2026-11-20T10:00:00", "2026-11-26T10:00:00", "2026-11-26",
               "20261120T10:00:00", "20261126T10:00:00", "20261126"]
    db.lessons.insert_many([{"id": f"w{n}", "barn_id": BARN, "start_time": start}
                            for n, start in enumerate(inside + outside)])
    read, real = [], operations._on_local_day
    monkeypatch.setattr(operations, "_on_local_day", lambda value, *rest: read.append(value) or real(value, *rest))
    headers = {"Authorization": f"Bearer {create_token('w_mgr', 'barn_manager', BARN)}"}
    response = client.get("/api/lessons", headers=headers, params={"day": DAY})
    assert response.status_code == 200 and response.json() == [], response.text[:300]
    assert set(inside) <= set(read), read
    assert not set(outside) & set(read), read


def test_a_start_that_cannot_be_read_is_sent_as_stored():
    """_barn_start never guesses: text it cannot parse goes back as stored, and the card says it cannot be read. Through
    the route, _on_local_day drops such a start first, so this is held here directly."""
    from routes.operations import _barn_start
    assert _barn_start("2026-11-23Tgarbage", ZoneInfo("America/Denver")) == "2026-11-23Tgarbage"
