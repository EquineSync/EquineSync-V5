"""FF-01-R006 (R006-1c-3): GET /trainer/operating-center names the zone of the barn it reads, so the trainer dashboard's
"Updated" badge tells its time on that barn's clock.

Lead's record, 23 Nov 2026, 22:08Z: "LastSyncedBadge barn clock goes to R006-1c."
The lead, 28 Nov 2026, 22:32Z: "TRAINER ZONE: one backend field on /trainer/operating-center's answer, the zone of the
barn the center reads. For a trainer the center reads with no barn, the same rule as 3."
Rule 3: "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it is ("your time"), never a
bare HH:MM that could be read as the barn's."

The barn the center reads is the request's barn: the one an X-Active-Barn header names for a member, else the
trainer's own. A trainer still in the workspace a sign-up starts in reads no barn, and is given no zone (null), so the
page says the time is the viewer's own. In-process, on the real app and its database; no clock is pinned (none is read).
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_ff01_r006"
OWN_WORKSPACE = "acct_owner_ff01_r006_trainer"
TRAINER = "ff01_r006_trainer"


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


def test_a_trainer_the_center_reads_with_no_barn_is_given_no_zone(client, isolated_app_database):
    db = isolated_app_database
    headers = _trainer(db, OWN_WORKSPACE, workspace="private")
    body = _center(client, headers)
    assert "timezone" in body
    assert body["timezone"] is None


def test_the_zone_is_the_active_barns_when_the_trainer_works_in_another(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "R006 Barn", "status": "active", "timezone": "America/Denver"})
    headers = _trainer(db, OWN_WORKSPACE, workspace="private")
    db.account_memberships.insert_one({"id": "am_ff01_r006", "user_id": TRAINER, "account_type": "facility",
                                       "barn_id": BARN, "role": "trainer", "membership_status": "active",
                                       "role_status": "active"})
    assert _center(client, headers)["timezone"] is None
    assert _center(client, {**headers, "X-Active-Barn": BARN})["timezone"] == "America/Denver"
