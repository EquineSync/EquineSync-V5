"""Lead ruling, 9 Nov 2026 (no switch): a share (the FD-27 granted view) never hands its recipient anyone's account id.
After #1309 removed providers' ids from notes and assignments, these sections still carried ids: a daily check's
checker, an alert's acknowledger and closer (barn staff), and a removed provider assignment's remover and the person it
was removed for, possibly a minor, even when the share hides the owner's identity. Every *_user_id / *_user_ids key is
now left out of daily checks, alerts and provider assignments; EquineSync support's horse view (every_barn) keeps them
for case work. Changing what a share shows asks a share reviewed before to be reviewed again (projection_version)."""
import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from test_provider_visits_screen_contract import BARN, MANAGER, OWNER, VET, seed

MINOR = "pvs-minor"
GRANT = {"id": "g-buyer", "category": "buyer", "redactions": ["owner_identity"]}


def _world(db):
    seed(db)
    db.horse_daily_check_logs.insert_one({"id": "dc-1", "horse_id": "pvs-h1", "barn_id": BARN, "check_type": "water",
                                          "status": "ok", "checked_at": "2026-11-09T08:00:00+00:00",
                                          "checked_by_user_id": MANAGER})
    db.horse_ledger_alerts.insert_one({"id": "al-1", "horse_id": "pvs-h1", "barn_id": BARN, "alert_type": "missed_feed",
                                       "severity": "medium", "status": "acknowledged",
                                       "last_seen_at": "2026-11-09T08:00:00+00:00",
                                       "acknowledged_by_user_id": MANAGER, "closed_by_user_id": None})
    db.horse_provider_assignments.insert_one({"id": "pvs-hpa-gone", "horse_id": "pvs-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "revoked", "category": "vet",
                                              "revoked_by_user_id": OWNER, "revoked_for_user_id": MINOR})


def _view(db, **kw):
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, GRANT, **kw)
        finally:
            motor.close()
    return asyncio.run(compose())


def _ids(rows):
    return {k for r in rows for k in r if k.endswith("_user_id") or k.endswith("_user_ids")}


def test_a_share_hands_its_recipient_no_account_id_from_checks_alerts_or_assignments(isolated_app_database):
    db = isolated_app_database
    _world(db)
    view = _view(db)
    assert [c["id"] for c in view["daily_checks"]] == ["dc-1"] and [a["id"] for a in view["alerts"]] == ["al-1"]
    assert "pvs-hpa-gone" in {r["id"] for r in view["service_providers"]}          # the history still shows
    for section in ("daily_checks", "alerts", "service_providers"):
        assert _ids(view[section]) == set(), section
    flat = str({k: view[k] for k in ("daily_checks", "alerts", "service_providers")})
    for person in (MANAGER, OWNER, MINOR, VET):
        assert person not in flat, person                                          # never a minor's, staff's or owner's
    assert view["daily_checks"][0]["check_type"] == "water" and view["alerts"][0]["status"] == "acknowledged"


def test_support_keeps_the_account_ids_for_case_work(isolated_app_database):
    db = isolated_app_database
    _world(db)
    view = _view(db, every_barn=True)
    assert view["daily_checks"][0]["checked_by_user_id"] == MANAGER
    assert view["alerts"][0]["acknowledged_by_user_id"] == MANAGER
    gone = next(r for r in view["service_providers"] if r["id"] == "pvs-hpa-gone")
    assert (gone["revoked_by_user_id"], gone["revoked_for_user_id"], gone["provider_user_id"]) == (OWNER, MINOR, VET)


@pytest.mark.parametrize("field", ["acknowledged_by_user_id", "some_future_user_ids"])
def test_a_field_added_later_is_left_out_too(isolated_app_database, field):
    db = isolated_app_database
    _world(db)
    db.horse_ledger_alerts.update_one({"id": "al-1"}, {"$set": {field: MANAGER}})
    assert field not in _view(db)["alerts"][0]
