"""Every barn staff role records daily checks: a barn owner running their own barn and a working student too, as
everywhere else in Care (barn_scope.BARN_STAFF_ROLES). Owners, guardians and riders still read, never write.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest

from test_owner_sees_everything import OWNER, _client, _db

BARN_OWNER = {"id": "bo-1", "role": "barn_owner", "barn_id": "barn-1", "email": "bo@x.test", "full_name": "Barn Owner"}
STUDENT = {"id": "ws-1", "role": "working_student", "barn_id": "barn-1", "email": "ws@x.test", "full_name": "Student"}
RIDER = {"id": "rider-9", "role": "rider", "barn_id": "barn-1", "email": "r9@x.test"}
PARENT = {"id": "parent-9", "role": "parent", "barn_id": "barn-1", "email": "p9@x.test"}


def _check(client, i):
    return client.post("/api/horse-ledger/h-bella/daily-checks",
                       json={"check_type": "water", "status": "ok", "client_write_id": f"bs-check-{i:06d}"})


@pytest.mark.parametrize("staff", [BARN_OWNER, STUDENT])
def test_a_barn_owner_and_a_working_student_record_daily_checks(staff):
    db = _db()
    db.users.rows.append(dict(staff))
    r = _check(_client(db, staff), 1)
    assert r.status_code in (200, 201), r.text
    row = next(c for c in db.horse_daily_check_logs.rows if c.get("checked_by_user_id") == staff["id"])
    assert row["check_type"] == "water" and row["status"] == "ok"


@pytest.mark.parametrize("reader", [OWNER, RIDER, PARENT])
def test_owners_riders_and_guardians_still_cannot_record_one(reader):
    db = _db()
    db.users.rows.append(dict(reader))
    before = len(db.horse_daily_check_logs.rows)
    assert _check(_client(db, reader), 2).status_code in (403, 404)
    assert len(db.horse_daily_check_logs.rows) == before


def test_the_vet_and_staff_roles_the_gate_always_admitted_still_record():
    for staff in ({"id": "vet-1", "role": "vet", "barn_id": "barn-1", "email": "v@x.test"},
                  {"id": "st-1", "role": "staff", "barn_id": "barn-1", "email": "s@x.test"}):
        db = _db()
        db.users.rows.append(dict(staff))
        assert _check(_client(db, staff), 3).status_code in (200, 201), staff["role"]
        assert any(c.get("checked_by_user_id") == staff["id"] for c in db.horse_daily_check_logs.rows), staff["role"]


# ---------------- the app's paths: recovery draft, alert close, reads ----------------

@pytest.mark.parametrize("role", ["barn_owner", "working_student"])
def test_the_apps_daily_check_draft_opens_for_the_new_staff_roles(role):
    from test_input_recovery import client as recovery_client, open_draft
    c, db, _ = recovery_client(user={"id": "actor", "barn_id": "barn", "role": role})
    db.horses.rows.append({"id": "horse", "barn_id": "barn"})
    opened = open_draft(c, "care_daily_check", subject_id="horse", source_version="check_type:general")
    assert opened["draft_id"]  # the drawer can preserve the form before the check is queued


@pytest.mark.parametrize("role", ["barn_owner", "working_student"])
def test_the_alert_close_editor_admits_the_new_staff_roles(role):
    import asyncio
    from core import recovery_care_editors as editors
    db = _db()
    alert = db.horse_ledger_alerts.rows[0]
    user = {"id": "actor", "role": role, "barn_id": "barn-1"}
    asyncio.run(editors.authorize(db, user, {"adapter": "care_editor_alert_close", "source_version": editors.SOURCE_VERSION,
                                             "subject_id": alert["horse_id"], "record_id": alert["id"]}))


def test_the_alert_close_editor_still_refuses_an_owner():
    import asyncio
    from fastapi import HTTPException
    from core import recovery_care_editors as editors
    db = _db()
    alert = db.horse_ledger_alerts.rows[0]
    with pytest.raises(HTTPException):
        asyncio.run(editors.authorize(db, dict(OWNER), {"adapter": "care_editor_alert_close",
                                                        "source_version": editors.SOURCE_VERSION,
                                                        "subject_id": alert["horse_id"], "record_id": alert["id"]}))


@pytest.mark.parametrize("staff", [BARN_OWNER, STUDENT])
def test_the_new_staff_roles_read_checks_alerts_and_history_as_staff(staff):
    db = _db()
    db.users.rows.append(dict(staff))
    c = _client(db, staff)
    for path in ("daily-checks", "alerts", "history"):
        assert c.get(f"/api/horse-ledger/h-bella/{path}").status_code == 200, path


def test_one_role_set_serves_every_daily_check_gate():
    from pathlib import Path
    from core import barn_scope, input_recovery
    assert input_recovery._daily_check_roles() is barn_scope.DAILY_CHECK_ROLES
    root = Path(__file__).resolve().parents[1]
    for rel in ("core/input_recovery.py", "core/recovery_care_editors.py", "core/ai_care_handoffs.py"):
        src = (root / rel).read_text()
        assert "DAILY_CHECK_ROLES" in src and '"groom", "trainer", "vet", "staff"}' not in src, rel  # no private copy
    assert {"barn_owner", "working_student", "vet", "staff"} <= barn_scope.DAILY_CHECK_ROLES
    assert not {"horse_owner", "parent", "rider"} & barn_scope.DAILY_CHECK_ROLES


# ---------------- a barn owner is barn management (lead, 31 Oct): experience gate, amend, reopen ----------------

def _requires_advanced(db):
    db.horse_care_profiles.rows[0].setdefault("handling_behavior", {})["required_staff_experience_level"] = "advanced"


def test_a_barn_owner_bypasses_the_experience_gate_and_a_working_student_does_not():
    db = _db()
    db.users.rows += [dict(BARN_OWNER), dict(STUDENT)]
    _requires_advanced(db)
    assert _check(_client(db, BARN_OWNER), 10).status_code in (200, 201)
    assert _check(_client(db, STUDENT), 11).status_code == 403


def test_a_barn_owner_amends_another_persons_check_and_a_working_student_does_not():
    db = _db()
    other = {**STUDENT, "id": "ws-2"}
    db.users.rows += [dict(BARN_OWNER), dict(STUDENT), dict(other)]
    made = _check(_client(db, STUDENT), 12)
    cid = made.json()["id"]
    url = f"/api/horse-ledger/h-bella/daily-checks/{cid}"
    assert _client(db, other).patch(url, json={"status": "needs_attention"}).status_code == 403
    assert _client(db, BARN_OWNER).patch(url, json={"status": "needs_attention"}).status_code == 200


def test_a_barn_owner_reopens_an_alert_and_a_working_student_does_not():
    db = _db()
    db.users.rows += [dict(BARN_OWNER), dict(STUDENT)]
    db.horse_ledger_alerts.rows[0]["status"] = "closed"
    url = "/api/horse-ledger/h-bella/alerts/al-1"
    assert _client(db, STUDENT).patch(url, json={"status": "open"}).status_code == 403
    assert _client(db, BARN_OWNER).patch(url, json={"status": "open"}).status_code == 200
