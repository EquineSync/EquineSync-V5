"""FF-01-R006 (R006-1c-3): GET /trainer/operating-center names the zone of the barn it reads, so the trainer dashboard's
"Updated" badge tells its time on that barn's clock.

Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
The lead's R006-1c rulings (28 Nov 2026): "TRAINER ZONE: one backend field on /trainer/operating-center's answer, the zone of the
barn the center reads. For a trainer the center reads with no barn, the same rule as 3."
Rule 3: "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it is ("your time"), never a
bare HH:MM that could be read as the barn's."

The lead's later ruling on the center's zone (#1770, choice B): "The rule underneath rules 2 and 3 is "the badge names the clock the
data was computed on". For the center that is barn_zone(resolve_barn_id(user)), which already returns the default zone
for an id with no barn record, exactly as /tasks/today does. So the center's timezone is never null, the trainer's Today
and dashboard agree ... ", your time" stays for the provider page alone, which has no barn at all."

The barn the center reads is the request's barn: the one an X-Active-Barn header names for a member, else the
trainer's own. A trainer still in the workspace a sign-up starts in is given the zone GET /tasks/today counts their day
on, the default zone, whether or not that workspace has a row yet (a plan's checkout writes one, with no zone).
In-process, on the real app and its database; no clock is pinned (none is read).
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.barn_clock import DEFAULT_TIMEZONE
from core.barn_joining import private_workspace_id

BARN = "barn_ff01_r006"
TRAINER = "ff01_r006_trainer"
OWN_WORKSPACE = private_workspace_id({"id": TRAINER, "role": "trainer"})


def _trainer(db, barn_id, **extra):
    db.users.insert_one({"id": TRAINER, "email": f"{TRAINER}@example.test", "full_name": "R006 Trainer",
                         "role": "trainer", "barn_id": barn_id, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", **extra})
    return {"Authorization": f"Bearer {create_token(TRAINER, 'trainer', barn_id)}"}


def _center(client, headers):
    response = client.get("/api/trainer/operating-center", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("zone, named", [("America/Denver", "America/Denver"), (None, "America/New_York")],
                         ids=["zone_set", "no_zone_set"])
def test_the_center_names_its_barns_zone_as_the_barns_day_does(client, isolated_app_database, zone, named):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "R006 Barn", "status": "active", **({"timezone": zone} if zone else {})})
    headers = _trainer(db, BARN)
    assert _center(client, headers)["timezone"] == named
    # A barn with no zone set reads on the default zone, as GET /tasks/today names it for the same trainer.
    day = client.get("/api/tasks/today", headers=headers)
    assert day.status_code == 200, day.text
    assert day.json()["timezone"] == named


def _todays_zone(client, headers):
    day = client.get("/api/tasks/today", headers=headers)
    assert day.status_code == 200, day.text
    return day.json()["timezone"]


@pytest.mark.parametrize("row", [None, {"account_type": "individual_owner", "billing_scope": "standalone_individual_owner",
                                        "name": "R006 Trainer Membership"}],
                         ids=["no_row_yet", "the_row_a_plans_checkout_writes"])
def test_a_trainer_in_their_own_workspace_is_given_the_zone_their_today_is_counted_on(client, isolated_app_database, row):
    """The lead's ruling on the center's zone (choice B): "A test that the center and /tasks/today name the same zone for such an id." Never null, and
    the same as the trainer's Today: the default zone, with or without the workspace's own row."""
    db = isolated_app_database
    if row:
        db.barns.insert_one({"id": OWN_WORKSPACE, "owner_user_id": TRAINER, **row})
    headers = _trainer(db, OWN_WORKSPACE, workspace="private")
    body = _center(client, headers)
    assert body["timezone"] == _todays_zone(client, headers) == DEFAULT_TIMEZONE


def test_the_zone_is_the_active_barns_when_the_trainer_works_in_another(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "R006 Barn", "status": "active", "timezone": "America/Denver"})
    headers = _trainer(db, OWN_WORKSPACE, workspace="private")
    db.account_memberships.insert_one({"id": "am_ff01_r006", "user_id": TRAINER, "account_type": "facility",
                                       "barn_id": BARN, "role": "trainer", "membership_status": "active",
                                       "role_status": "active"})
    # In their own workspace, the default zone, as their Today; in the barn they work in, that barn's.
    assert _center(client, headers)["timezone"] == _todays_zone(client, headers) == DEFAULT_TIMEZONE
    active = {**headers, "X-Active-Barn": BARN}
    assert _center(client, active)["timezone"] == _todays_zone(client, active) == "America/Denver"
