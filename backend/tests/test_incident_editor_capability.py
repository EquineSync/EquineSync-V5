"""Incident escalate/evidence through the care editor need the same capability as the direct routes.

The direct routes declare require_capability("incident:escalate" / "incident:evidence"). The care-editor commands
(POST /editor-commands/care_editor_incident/escalate|evidence) call the same callbacks directly, so the route
dependency does not run there; the editor's authorize (core/recovery_care_editors) requires incident:evidence for
every incident action, and each action now also checks its own capability (lead, 1 Nov). Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.recovery_care_editors import SOURCE_VERSION

BARN = "barn_inc_ed"
USERS = {"mgr_ie": "barn_manager", "groom_ie": "groom", "owner_ie": "horse_owner", "rider_ie": "rider",
         "parent_ie": "parent", "farrier_ie": "farrier", "bowner_ie": "barn_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Incident Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "date_of_birth": "1990-01-01"})
    db.horses.insert_one({"id": "h_ie", "barn_id": BARN, "name": "Juniper", "owner_id": "owner_ie",
                          "primary_owner_id": "owner_ie", "owner_ids": ["owner_ie"]})
    # The owner's own report about their own horse: the reader clause lets them see it.
    db.incidents.insert_one({"id": "inc_ie", "barn_id": BARN, "horse_id": "h_ie", "type": "injury", "title": "Cut",
                             "description": "Small cut", "severity": "minor", "status": "open",
                             "occurred_at": "2026-10-31T10:00:00+00:00", "reported_by_user_id": "owner_ie",
                             "evidence_count": 0})
    return db


def command(client, user, action, data, rid):
    source = client.get("/api/editor-sources/care_editor_incident", headers=h(user), params={"subject_id": "inc_ie"})
    base = source.json().get("source_version") if source.status_code == 200 else "none"
    return client.post(f"/api/editor-commands/care_editor_incident/{action}", headers=h(user), json={
        "request_id": rid, "context": {"subject_id": "inc_ie", "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": base, "data": data})


ESCALATE = {"level": "manager", "note": "SMOKE"}
EVIDENCE = {"kind": "statement", "text": "SMOKE statement"}


@pytest.mark.parametrize("user", ["owner_ie", "rider_ie", "parent_ie", "farrier_ie", "bowner_ie"])
def test_roles_without_the_capability_cannot_escalate_or_add_evidence_through_the_editor(client, db, user):
    for action, data in (("escalate", ESCALATE), ("evidence", EVIDENCE)):
        r = command(client, user, action, data, f"ie-{user}-{action}")
        assert r.status_code == 403, (user, action, r.status_code, r.text[:200])
    row = db.incidents.find_one({"id": "inc_ie"})
    assert row.get("evidence_count", 0) == 0 and not row.get("escalations")


@pytest.mark.parametrize("user", ["groom_ie", "mgr_ie"])
def test_staff_with_the_capability_still_escalate_and_add_evidence_through_the_editor(client, db, user):
    r = command(client, user, "escalate", ESCALATE, f"ie-{user}-escalate")
    assert r.status_code == 200, r.text[:300]
    r = command(client, user, "evidence", EVIDENCE, f"ie-{user}-evidence")
    assert r.status_code == 200, r.text[:300]
    assert db.incidents.find_one({"id": "inc_ie"})["evidence_count"] == 1


def test_escalate_through_the_editor_checks_its_own_capability_not_only_evidence(client, db, monkeypatch):
    # The editor's authorize checks incident:evidence for every incident action; until 1 Nov escalate had no check of
    # its own, so it was only safe while the two capabilities named the same roles. Make them differ: a groom keeps
    # evidence but loses escalate, and is refused on both paths.
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, "incident:escalate", set(permissions.STAFF_ROLES) - {"groom"})
    direct = client.post("/api/incidents/inc_ie/escalate", headers=h("groom_ie"), json=ESCALATE)
    assert direct.status_code == 403
    r = command(client, "groom_ie", "escalate", ESCALATE, "ie-groom-escalate-narrowed")
    assert r.status_code == 403, r.text[:300]
    assert not db.incidents.find_one({"id": "inc_ie"}).get("escalations")
    assert command(client, "groom_ie", "evidence", EVIDENCE, "ie-groom-evidence-narrowed").status_code == 200


def _dose(db):
    db.tasks.insert_one({"id": "t_ie", "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": "medication",
                         "status": "scheduled", "scheduled_at": "2026-10-31T08:00:00+00:00", "linked_horse_ids": ["h_ie"],
                         "priority": "normal"})


EXCEPTION = {"task_id": "t_ie", "reason": "Vet said hold it", "substitute_action": "Cold hosed"}


@pytest.mark.parametrize("user", ["groom_ie", "mgr_ie"])
def test_staff_record_a_care_exception_through_the_editor(client, db, user):
    _dose(db)
    r = command(client, user, "care_exception", EXCEPTION, f"ie-{user}-exception")
    assert r.status_code == 200, r.text[:300]
    assert db.tasks.find_one({"id": "t_ie"})["status"] == "skipped"
    assert db.incident_care_exceptions.find_one({"incident_id": "inc_ie"})["substitute_action"] == "Cold hosed"


@pytest.mark.parametrize("user", ["owner_ie", "rider_ie", "parent_ie", "farrier_ie", "bowner_ie"])
def test_others_can_t_record_a_care_exception_through_the_editor(client, db, user):
    _dose(db)
    r = command(client, user, "care_exception", EXCEPTION, f"ie-{user}-exception")
    assert r.status_code == 403, (user, r.status_code, r.text[:200])
    assert db.tasks.find_one({"id": "t_ie"})["status"] == "scheduled"


@pytest.mark.parametrize("change,status", [({"status": "completed"}, 409), ({"linked_horse_ids": ["h_other"]}, 409),
                                           ({"category": "turnout_out"}, 409), ({"barn_id": "barn_far"}, 404)])
def test_a_refused_care_exception_leaves_the_editor_free(client, db, change, status):
    _dose(db)
    db.tasks.update_one({"id": "t_ie"}, {"$set": change})
    refused = command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-refused")
    assert refused.status_code == status, refused.text[:300]
    # Refused before the claim: no receipt is left pending, so the form isn't held waiting on an outcome.
    from core.editor_commands import COLLECTION
    assert db[COLLECTION].count_documents({"request_id": "ie-refused", "state": "pending"}) == 0
    db.tasks.update_one({"id": "t_ie"}, {"$set": {"status": "scheduled", "linked_horse_ids": ["h_ie"], "category": "medication",
                                                   "barn_id": BARN}})
    assert command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-after").status_code == 200


def test_a_blank_reason_is_refused_before_the_claim(client, db):
    _dose(db)
    assert command(client, "mgr_ie", "care_exception", {**EXCEPTION, "reason": "  "}, "ie-blank").status_code == 422
    from core.editor_commands import COLLECTION
    assert db[COLLECTION].count_documents({"request_id": "ie-blank", "state": "pending"}) == 0
    assert command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-after-blank").status_code == 200


def _pending(db, rid):
    from core.editor_commands import COLLECTION
    return db[COLLECTION].count_documents({"request_id": rid, "state": "pending"})


def test_a_resolved_incident_refuses_before_the_claim(client, db):
    _dose(db)
    db.incidents.update_one({"id": "inc_ie"}, {"$set": {"status": "resolved"}})
    assert command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-resolved").status_code == 409
    assert _pending(db, "ie-resolved") == 0


def _half_done(db, outcome="skipped"):
    _dose(db)
    db.tasks.update_one({"id": "t_ie"}, {"$set": {"status": "skipped"}})
    db.task_completions.insert_one({"id": "c_half", "task_id": "t_ie", "tenant_id": "default", "barn_id": BARN,
                                    "client_completion_id": "incident-inc_ie-t_ie-0", "outcome": outcome,
                                    "payload_actual": {"reason": "Vet said hold it"}, "completed_by_user_id": "groom_ie",
                                    "completed_at": "2026-10-31T08:05:00+00:00"})


def test_a_half_done_try_is_finished_through_the_editor(client, db):
    _half_done(db)
    r = command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-finish")
    assert r.status_code == 200, r.text[:300]
    assert db.incident_care_exceptions.find_one({"_id": "c_half"})["by_user_id"] == "groom_ie"


def test_a_half_done_try_corrected_to_done_refuses_before_the_claim(client, db):
    _half_done(db, outcome="done")
    assert command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-corrected").status_code == 409
    assert _pending(db, "ie-corrected") == 0


def test_a_recorded_try_replays_through_the_editor(client, db):
    _dose(db)
    first = command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-first")
    again = command(client, "mgr_ie", "care_exception", EXCEPTION, "ie-again")
    assert first.status_code == again.status_code == 200, (first.text[:200], again.text[:200])
    assert db.incident_care_exceptions.count_documents({"incident_id": "inc_ie"}) == 1


def test_someone_delegated_evidence_who_isn_t_staff_is_refused_before_the_claim(client, db, monkeypatch):
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, "incident:evidence", set(permissions.CAPABILITIES["incident:evidence"]) | {"rider"})
    _dose(db)
    assert command(client, "rider_ie", "care_exception", EXCEPTION, "ie-rider").status_code == 403
    assert _pending(db, "ie-rider") == 0
    assert db.tasks.find_one({"id": "t_ie"})["status"] == "scheduled"
