"""A delegate who isn't staff reads no more in an incident write's answer than in their own read of it (#2229, lead
8023802158). The escalate, resolve, evidence and preserve answers go through ``core.incident_reading`` for anyone who
isn't barn staff, as GET /incidents/{id} does; staff keep the whole row. ``incident:resolve`` is delegable today
(``core.delegation.DELEGABLE_CAPABILITIES``), so resolve and preserve are reached through a real delegation; escalate
and evidence are reached by widening the capability for the test. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ida"
USERS = {"owner_d": "horse_owner", "reporter_d": "horse_owner", "manager_d": "barn_manager", "groom_d": "groom"}
# The lists the production IncidentDetail.jsx reads, kept empty so an older copy of the app never breaks on a missing
# one (#1700 8031586656: it reads emergency_contacts.length with no guard).
OLD_APP_LISTS = {"escalations", "evidence", "emergency_contacts", "escalation_levels", "safety_stops"}
OWNER_KEYS = {"id", "horse_id", "horse_name", "type", "title", "description", "severity", "occurred_at", "status",
              "follow_up", "resolution", "resolved_at", "loose_horse", "medication_error",
              "care_exceptions"} | OLD_APP_LISTS
REPORTER_KEYS = {"id", "horse_id", "horse_name", "type", "title", "description", "severity", "occurred_at", "status",
                 "loose_horse", "medication_error", "care_exceptions"} | OLD_APP_LISTS
STAFF_WORDS = ("Owner phoned at home", "Mia Manager", "Gus Groom", "STAFF-STATEMENT", "groom_d", "manager_d")


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _iso(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Delegate Barn", "status": "active", "timezone": "UTC"})
    names = {"manager_d": "Mia Manager", "groom_d": "Gus Groom"}
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": names.get(uid, uid), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "date_of_birth": "1990-01-01"})
    db.horses.insert_one({"id": "h_d", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "owner_d"})
    db.incidents.insert_many([{
        "id": inc, "barn_id": BARN, "horse_id": "h_d", "horse_name": "Comet", "type": "injury", "title": "Kick",
        "description": "Swelling", "severity": "moderate", "status": "open", "occurred_at": _iso(-1),
        "follow_up": "Cold hosed", "reported_by": "Gus Groom", "reported_by_user_id": reporter, "evidence_count": 1,
        "escalations": [{"id": "e1", "level": "manager", "note": "Owner phoned at home", "by_name": "Mia Manager",
                         "by_user_id": "manager_d", "at": _iso(-1)}]}
        for inc, reporter in (("inc_d", "groom_d"), ("inc_r", "reporter_d"))])
    db.incidents.update_one({"id": "inc_r"}, {"$set": {"horse_id": "h_other", "horse_name": "Other"}})
    db.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other", "status": "active", "owner_id": "nobody"})
    db.incident_evidence.insert_one({"id": "ev_staff", "barn_id": BARN, "incident_id": "inc_d", "kind": "statement",
                                     "text": "STAFF-STATEMENT", "recorded_by_name": "Gus Groom",
                                     "recorded_at": _iso(-1), "sha256": "x"})
    return db


def _delegate(db, to_user, capabilities=("incident:resolve",)):
    db.delegations.insert_one({"id": f"dlg_{to_user}", "barn_id": BARN, "from_user_id": "manager_d",
                               "to_user_id": to_user, "status": "active", "capabilities": list(capabilities),
                               "starts_at": _iso(-1), "ends_at": _iso(5)})


def _widen(monkeypatch, capability, role="horse_owner"):
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, capability, set(permissions.CAPABILITIES[capability]) | {role})


def _says_no_more_than_the_read(answer, keys=OWNER_KEYS):
    assert answer.status_code == 200, answer.text
    assert set(answer.json()) == keys, sorted(answer.json())
    for word in STAFF_WORDS:
        assert word not in answer.text, word


def test_a_delegate_who_resolves_reads_the_owner_view(client, world):
    _delegate(world, "owner_d")
    answer = client.post("/api/incidents/inc_d/resolve", headers=h("owner_d"), json={"resolution": "Healed well"})
    _says_no_more_than_the_read(answer)
    assert answer.json().get("status") == "resolved" and answer.json().get("resolution") == "Healed well"
    assert "owner_d" not in answer.text  # the resolver's id, kept on the row, isn't in the answer
    assert (world.incidents.find_one({"id": "inc_d"}) or {}).get("resolved_by_user_id") == "owner_d"


def test_a_delegate_who_preserves_reads_the_owner_view(client, world):
    _delegate(world, "owner_d")
    answer = client.post("/api/incidents/inc_d/preserve", headers=h("owner_d"))
    _says_no_more_than_the_read(answer)
    for key in ("preserved_by_name", "preserved_chain_sha256", "preserved_evidence_ids"):
        assert key not in answer.text, key
    assert (world.incidents.find_one({"id": "inc_d"}) or {}).get("preserved_evidence_count") == 1


def test_a_delegate_who_only_reported_it_reads_the_reporter_s_view(client, world):
    _delegate(world, "reporter_d")
    answer = client.post("/api/incidents/inc_r/resolve", headers=h("reporter_d"), json={"resolution": "Healed well"})
    _says_no_more_than_the_read(answer, REPORTER_KEYS)
    assert answer.json().get("status") == "resolved" and "Healed well" not in answer.text


def test_a_non_staff_escalation_answer_reads_the_owner_view(client, world, monkeypatch):
    _widen(monkeypatch, "incident:escalate")
    answer = client.post("/api/incidents/inc_d/escalate", headers=h("owner_d"),
                         json={"level": "manager", "note": "Worse today"})
    _says_no_more_than_the_read(answer)
    assert "managers_notified" not in answer.json() and "Worse today" not in answer.text
    told = [n["user_id"] for n in world.notifications.find({"event_type": "incident.escalated", "event_id": "inc_d"})]
    assert told == ["manager_d"]  # the managers are still told


def test_a_non_staff_evidence_answer_reads_the_owner_view_and_names_the_entry(client, world, monkeypatch):
    _widen(monkeypatch, "incident:evidence")
    answer = client.post("/api/incidents/inc_d/evidence", headers=h("owner_d"),
                         json={"kind": "statement", "text": "OWNER-STATEMENT"})
    _says_no_more_than_the_read(answer, OWNER_KEYS | {"evidence_id"})
    assert "OWNER-STATEMENT" not in answer.text and "sha256" not in answer.text
    stored = world.incident_evidence.find_one({"incident_id": "inc_d", "text": "OWNER-STATEMENT"}) or {}
    assert stored.get("id") and answer.json().get("evidence_id") == stored.get("id")


@pytest.mark.parametrize("who,incident,keys", [("owner_d", "inc_d", OWNER_KEYS),
                                               ("reporter_d", "inc_r", REPORTER_KEYS)])
def test_a_write_s_answer_gives_an_older_app_copy_every_list_it_reads_empty(client, world, who, incident, keys):
    _delegate(world, who)
    answer = client.post(f"/api/incidents/{incident}/resolve", headers=h(who), json={"resolution": "Healed"})
    _says_no_more_than_the_read(answer, keys)
    body = answer.json()
    assert {key: body.get(key, "missing") for key in sorted(OLD_APP_LISTS)} == {
        key: [] for key in sorted(OLD_APP_LISTS)}


def test_staff_answers_keep_the_whole_row(client, world):
    resolved = client.post("/api/incidents/inc_d/resolve", headers=h("manager_d"), json={"resolution": "Healed"})
    assert resolved.status_code == 200 and resolved.json().get("resolved_by_name") == "Mia Manager", resolved.text
    world.incidents.update_one({"id": "inc_d"}, {"$set": {"status": "open"}})
    escalated = client.post("/api/incidents/inc_d/escalate", headers=h("groom_d"), json={"level": "vet", "note": "x"})
    assert escalated.status_code == 200, escalated.text
    assert "managers_notified" in escalated.json() and len(escalated.json().get("escalations") or []) == 2
    evidence = client.post("/api/incidents/inc_d/evidence", headers=h("groom_d"),
                           json={"kind": "statement", "text": "Seen at the gate"})
    assert evidence.status_code == 200 and evidence.json().get("text") == "Seen at the gate", evidence.text
    assert evidence.json().get("sha256") and evidence.json().get("recorded_by_name") == "Gus Groom"
    sealed = client.post("/api/incidents/inc_d/preserve", headers=h("manager_d"))
    assert sealed.status_code == 200 and sealed.json().get("preserved_by_name") == "Mia Manager", sealed.text
