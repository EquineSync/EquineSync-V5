"""FF-21-R007 / FF-21-AC007: one table for reminders, help and escalation.

Each row names trigger, recipient, channel and enabled state, and the three
kinds stay distinct. Need help is off by default, no due-time reminder is
invented, SMS is never used, and missing configuration shows on the row
instead of reading as delivered.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_notice_configuration as notices  # noqa: E402
from routes.care_notice_configuration import build_router  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, OWNER, TRAINER, _DB  # noqa: E402


def _db(*, managers=1, facility_on=False, trainer_on=False, quiet=False, open_alerts=0):
    db = _DB()
    users = [dict(GROOM), dict(TRAINER)] + [dict(MANAGER, id=f"manager-{i}") for i in range(int(managers))]
    db.seed("users", users)
    settings = []
    if facility_on:
        settings.append({"id": "s1", "barn_id": BARN, "scope": "facility", "enabled": True})
    if trainer_on:
        settings.append({"id": "s2", "barn_id": BARN, "scope": "trainer", "trainer_user_id": TRAINER["id"],
                         "enabled": True})
    db.seed("community_help_settings", settings)
    db.seed("community_help_alerts", [{"id": f"a{i}", "barn_id": BARN, "status": "open"} for i in range(open_alerts)])
    barn = {"id": BARN, "timezone": "America/Chicago"}
    if quiet:
        barn.update({"quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"})
    db.seed("barns", [barn])
    db.seed("barn", [])
    db.seed("care_help_settings", [])
    return db


def _rows(result):
    return {row["id"]: row for row in result["triggers"]}


def _config(db, env=None):
    return asyncio.run(notices.configuration(db, barn_id=BARN, env=env or {}))


def test_every_row_names_trigger_recipient_channel_enabled_and_kind():
    result = _config(_db())
    assert result["sms_used"] is False
    assert [row["id"] for row in result["triggers"]] == [t.id for t in notices.TRIGGERS]
    for row in result["triggers"]:
        assert row["kind"] in notices.KINDS
        for field in ("trigger", "recipient", "controlled_by", "quiet_hours", "acknowledgement", "accountable_owner"):
            assert isinstance(row[field], str) and row[field]
        assert isinstance(row["enabled"], bool) and "sms" not in row["channels"]
    kinds = {row["kind"] for row in result["triggers"]}
    assert kinds == {"due_reminder", "help_request", "required_escalation", "status_notice"}


def test_need_help_is_off_and_no_due_reminder_is_invented():
    rows = _rows(_config(_db()))
    assert rows["staff_need_help"]["enabled"] is False and rows["staff_need_help"]["missing_configuration"] == []
    assert rows["staff_need_help"]["kind"] == "help_request"
    assert rows["task_due_reminder"]["enabled"] is False and rows["task_due_reminder"]["channels"] == []
    assert rows["task_due_reminder"]["kind"] == "due_reminder"


def test_community_help_rows_follow_the_barn_and_trainer_switches():
    assert _rows(_config(_db()))["community_help_alert"]["enabled"] is False
    assert _rows(_config(_db(facility_on=True)))["community_help_alert"]["enabled"] is True
    rows = _rows(_config(_db(trainer_on=True)))
    assert rows["community_help_alert"]["enabled"] is True and rows["community_help_escalation"]["enabled"] is True
    off = _rows(_config(_db(facility_on=True), {"DISABLE_COMMUNITY_HELP_ESCALATION": "1"}))
    assert off["community_help_escalation"]["automatic"] is False
    assert off["community_help_escalation"]["missing_configuration"] == [
        "Automatic run is off here; only a manual run notifies"]


def test_open_alerts_still_escalate_after_the_program_is_switched_off():
    rows = _rows(_config(_db(open_alerts=2)))
    assert rows["community_help_alert"]["enabled"] is False
    assert rows["community_help_escalation"]["enabled"] is True
    assert _rows(_config(_db()))["community_help_escalation"]["enabled"] is False


def test_environment_switches_are_reported_truthfully():
    rows = _rows(_config(_db(), {"DISABLE_CARE_REMINDERS": "true", "DISABLE_TASK_MATERIALIZER": "yes"}))
    assert rows["provider_care_reminder"]["enabled"] is False
    assert rows["missed_care"]["enabled"] is True and rows["missed_care"]["automatic"] is False
    assert rows["missed_care"]["missing_configuration"] == ["Automatic run is off here; only a manual run notifies"]
    live = _rows(_config(_db()))
    assert live["provider_care_reminder"]["enabled"] is True and live["missed_care"]["automatic"] is True
    assert _rows(_config(_db(), {"DISABLE_NOTIFICATIONS": "true"}))["task_status_notices"]["enabled"] is False
    # Read exactly as core/lifespan.py reads it: a padded value is not "true".
    assert _rows(_config(_db(), {"DISABLE_TASK_MATERIALIZER": " true"}))["missed_care"]["automatic"] is True


def test_missing_manager_is_shown_not_assumed_delivered():
    rows = _rows(_config(_db(managers=0, facility_on=True)))
    for trigger in ("missed_care", "incident_escalation", "community_help_escalation"):
        assert rows[trigger]["missing_configuration"] == ["No barn admin or manager exists to receive it"]
    assert rows["community_help_alert"]["missing_configuration"] == [
        "No barn admin or manager: alerts for a horse without an assigned trainer reach nobody"]
    assert _rows(_config(_db(managers=2)))["missed_care"]["missing_configuration"] == []
    # An alert lane that is off is not reported as missing a recipient.
    assert _rows(_config(_db(managers=0)))["community_help_alert"]["missing_configuration"] == []


def test_a_sole_manager_who_escalates_tells_nobody_and_the_row_says_so():
    assert _rows(_config(_db(managers=1)))["incident_escalation"]["missing_configuration"] == [
        "Only one barn admin or manager: if they escalate, nobody else is told"]
    assert _rows(_config(_db(managers=2)))["incident_escalation"]["missing_configuration"] == []


def test_quiet_hours_are_stated_as_they_apply():
    result = _config(_db(quiet=True))
    assert result["quiet_hours"]["enabled"] is True and result["quiet_hours"]["start"] == "21:00"
    assert "inbox is never held" in result["quiet_hours"]["applies_to"]
    assert _config(_db())["quiet_hours"]["enabled"] is False
    # Switched on with an empty window, nothing is held, so it is not reported as on.
    db = _db()
    db.barns.rows[0].update({"quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "21:00"})
    assert _config(db)["quiet_hours"]["enabled"] is False


def test_need_help_row_follows_the_barn_setting_and_the_environment():
    on = {"CARE_NEED_HELP_ENABLED": "true"}
    db = _db()
    db.seed("care_help_settings", [{"barn_id": BARN, "need_help_enabled": True,
                                    "recipient_user_ids": ["manager-0"]}])
    assert _rows(_config(db, on))["staff_need_help"]["enabled"] is True
    assert _rows(_config(db, on))["staff_need_help"]["missing_configuration"] == []
    # Barn says on, environment says off: not live, and the row says why.
    off = _rows(_config(db))["staff_need_help"]
    assert off["enabled"] is False
    assert off["missing_configuration"] == ["Turned on for the barn, but Need help is not enabled in this environment"]
    # The only named recipient left the barn: on, but it reaches nobody.
    gone = _db(managers=0)
    gone.seed("care_help_settings", [{"barn_id": BARN, "need_help_enabled": True,
                                      "recipient_user_ids": ["manager-0"]}])
    assert _rows(_config(gone, on))["staff_need_help"]["missing_configuration"][0].startswith(
        "Need help is on but none of its named recipients")


def _client(user, db):
    async def current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api")
    return TestClient(app)


@pytest.mark.parametrize("user", [MANAGER, TRAINER])
def test_management_and_trainers_read_it(user):
    r = _client(user, _db()).get("/api/care/notice-configuration")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.json()["barn_id"] == BARN


@pytest.mark.parametrize("user", [GROOM, OWNER])
def test_staff_and_owners_do_not(user):
    assert _client(user, _db()).get("/api/care/notice-configuration").status_code == 403


def test_it_is_mounted_read_only_behind_the_facility_gate():
    import server
    from fastapi.routing import APIRoute
    routes = [r for r in server.app.routes if isinstance(r, APIRoute) and r.path == "/api/care/notice-configuration"]
    assert len(routes) == 1 and routes[0].methods - {"HEAD"} == {"GET"}
    calls = {d.call for d in routes[0].dependant.dependencies}
    assert calls & {d.dependency for d in server.PRODUCT_FACILITY_DEPS}
