"""turnout_plans.check_horse_record (FF-18-R004 / C72): writing an unset turnout field over another unset value
(None, "" or whitespace) is no change, so it neither asks for plan authority nor tells the owner of a change
(lead, 3 Nov, from Care's #1024 review). Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tbc"
USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Blank Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o", "stall": "",
                          "turnout_group": "  ", "turnout_schedule": None})
    return db


def edit(client, user, **fields):
    return client.patch("/api/horses/h_ace", headers=h(user), json=fields)


def test_turnout_plans_alone_an_unset_value_over_an_unset_value_needs_no_plan_authority(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    assert edit(client, "owner_o", stall=None, turnout_group="", name="Ace").status_code == 200
    refused = edit(client, "owner_o", stall="B4")                                     # a real change still needs it
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "plan_authority_required"


def test_with_c72_on_a_blank_rewrite_tells_the_owner_nothing(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    assert edit(client, "mgr_m", stall=None, turnout_group=" ", turnout_schedule="").status_code == 200
    assert db.notifications.count_documents({"event_type": "turnout.changed_by_facility"}) == 0
    assert edit(client, "mgr_m", stall="B4").status_code == 200                        # a real change: the owner hears
    assert db.notifications.count_documents({"event_type": "turnout.changed_by_facility"}) == 1


def test_stall_and_turnout_group_are_stored_as_checked(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    out = edit(client, "mgr_m", stall="  B4 ", turnout_group="   ").json()
    assert (out["stall"], out["turnout_group"]) == ("B4", None)
    assert edit(client, "mgr_m", stall="B4  ").status_code == 200
    assert db.notifications.count_documents({"event_type": "turnout.changed_by_facility"}) == 1   # padding alone: no change
